"""JSONL fallback for audit records when `audit_log` is unreachable (docs/01 §8).

One JSON object per line, file mode 0600, rotated at 10 MB × 5. Records carry the same
fields as query_logs plus `source`; they never contain bound values (NFR-06).

Every append (and rotation) and every replay claim run under one exclusive inter-process
lock (Django file lock on a file next to the log). An append opens, writes and closes the
file by path, so once audit_replay_fallback has moved a file away under the lock no writer
can add to it any more. Claimed files go through `<log>.claimed/` and end up in
`<log>.archive/`; rejected lines are copied to `<log>.quarantine/`. Nothing here is ever
deleted automatically, except the oldest backup when rotation has no room left (logged).
"""

import json
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.files import locks
from django.utils import timezone

MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5

logger = logging.getLogger(__name__)
_thread_lock = threading.Lock()


class LockBusy(RuntimeError):
    """A non-blocking fallback file lock is held by another process."""


def log_path() -> str:
    default = Path(settings.BASE_DIR) / "logs" / "audit_fallback.jsonl"
    return str(getattr(settings, "AUDIT_FALLBACK_LOG", default))


def _base() -> Path:
    return Path(log_path())


def claimed_dir() -> Path:
    base = _base()
    return base.with_name(f"{base.name}.claimed")


def archive_dir() -> Path:
    base = _base()
    return base.with_name(f"{base.name}.archive")


def quarantine_dir() -> Path:
    base = _base()
    return base.with_name(f"{base.name}.quarantine")


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _open_private(path: Path, flags: int) -> int:
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
    except OSError:
        os.close(fd)
        raise
    return fd


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


@contextmanager
def _flock(name: str, *, blocking: bool = True) -> Iterator[None]:
    base = _base()
    _private_dir(base.parent)
    fd = _open_private(base.with_name(f".{base.name}.{name}"), os.O_RDWR | os.O_CREAT)
    try:
        flags = locks.LOCK_EX if blocking else locks.LOCK_EX | locks.LOCK_NB
        if not locks.lock(fd, flags):
            raise LockBusy(f"audit fallback {name} is held by another process")
        try:
            yield
        finally:
            locks.unlock(fd)
    finally:
        os.close(fd)


@contextmanager
def _exclusive() -> Iterator[None]:
    """The append/rotate/claim lock: between processes (flock) and threads (Lock)."""
    with _thread_lock, _flock("lock"):
        yield


@contextmanager
def replay_guard() -> Iterator[None]:
    """At most one audit_replay_fallback at a time; LockBusy if one is running."""
    with _flock("replay.lock", blocking=False):
        yield


def _files(base: Path) -> list[Path]:
    """Oldest first: rotated backups .5 … .1, then the live file."""
    candidates = [Path(f"{base}.{n}") for n in range(BACKUP_COUNT, 0, -1)] + [base]
    return [p for p in candidates if p.exists()]


def _rotate(base: Path) -> None:
    oldest = Path(f"{base}.{BACKUP_COUNT}")
    if oldest.exists():
        # Data loss: replay did not run for 50 MB of fallback records. No content is logged.
        logger.error("audit fallback rotation discarded the oldest backup file")
        oldest.unlink()
    for n in range(BACKUP_COUNT - 1, 0, -1):
        src = Path(f"{base}.{n}")
        if src.exists():
            src.rename(f"{base}.{n + 1}")
    base.rename(f"{base}.1")


def append(record: dict) -> None:
    """Append one line. Never raises: the business operation must not fail (docs/01 §8).

    A failure is logged as an ERROR on this module's logger, without the record."""
    try:
        data = (json.dumps(record, sort_keys=True, default=str) + "\n").encode("utf-8")
        base = _base()
        with _exclusive():
            size = base.stat().st_size if base.exists() else 0
            if size and size + len(data) > MAX_BYTES:
                _rotate(base)
                size = 0
            fd = _open_private(base, os.O_RDWR | os.O_CREAT | os.O_APPEND)
            try:
                if size:
                    os.lseek(fd, size - 1, os.SEEK_SET)
                if size and os.read(fd, 1) != b"\n":
                    data = b"\n" + data  # a crash cut the last line: keep this one whole
                _write_all(fd, data)
            finally:
                os.close(fd)
    except Exception as exc:  # anything at all: must never reach business code
        logger.error("audit fallback record could not be written (%s)", type(exc).__name__)


def claim() -> list[Path]:
    """Move every fallback file into the claimed dir under the append lock and return all
    claimed files oldest first (leftovers of an interrupted replay come first)."""
    base = _base()
    target = claimed_dir()
    with _exclusive():
        _private_dir(target)
        stamp = timezone.now().strftime("%Y%m%dT%H%M%S%fZ")
        for order, src in enumerate(_files(base)):
            move_no_overwrite(src, target / f"{stamp}-{order:02d}-{src.name}")
    return sorted(p for p in target.iterdir() if p.is_file())


def move_no_overwrite(src: Path, dst: Path) -> None:
    """rename() that never replaces an existing file; safe to repeat after a crash. The
    moved file is (re)set to mode 0600 whatever created it."""
    try:
        os.link(src, dst)
    except FileExistsError:
        if not os.path.samefile(src, dst):
            raise
    os.chmod(dst, 0o600)
    os.unlink(src)


def archive(path: Path) -> Path:
    dst = _private_dir(archive_dir()) / path.name
    move_no_overwrite(path, dst)
    return dst


def write_quarantine(source_name: str, entries: list[dict]) -> Path:
    """(Re)write the quarantine file of one claimed file atomically, mode 0600, so a replay
    repeated after a crash produces the same file instead of duplicate entries."""
    qdir = _private_dir(quarantine_dir())
    final = qdir / f"{source_name}.quarantine.jsonl"
    tmp = qdir / f".{final.name}.tmp"
    fd = _open_private(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    try:
        _write_all(fd, "".join(json.dumps(e, sort_keys=True) + "\n" for e in entries).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, final)
    return final
