"""Shared helpers for the audit tests (read query_logs through the owner `default` role)."""

import json
import threading
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import cast

from django.db import connection, connections, transaction
from django.utils import timezone

LOG_COLUMNS = "sanitized_sql, param_count, query_type, tx_status, tx_batch_uuid"


def logs(marker: str) -> list[tuple]:
    """query_logs rows whose SQL template contains `marker`, oldest first."""
    with connection.cursor() as cur:
        cur.execute(
            f"SELECT {LOG_COLUMNS} FROM query_logs WHERE sanitized_sql LIKE %s"  # noqa: S608
            " ORDER BY query_id",
            [f"%{marker}%"],
        )
        return cur.fetchall()


def statuses(marker: str) -> list[str]:
    return [row[3] for row in logs(marker)]


def run(sql: str, params=None) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def plain_atomic(**kwargs) -> AbstractContextManager[None]:
    """transaction.atomic() typed for pyright (no django-stubs)."""
    return cast(AbstractContextManager[None], transaction.atomic(**kwargs))


def in_thread[T](fn: Callable[[], T]) -> T:
    """Run `fn` on another thread, i.e. on its own `default`/`audit_log` sessions (outside
    any audit wrapper or open scope of the caller); re-raise its exception here."""
    result: list[T] = []
    errors: list[BaseException] = []

    def target() -> None:
        try:
            result.append(fn())
        except BaseException as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=60)
    if errors:
        raise errors[0]
    return result[0]


def age_rows(where: str, params: list, interval: str) -> None:
    """Move executed_at of the matching rows back by `interval` (committed, other session)."""
    in_thread(
        lambda: run(
            f"UPDATE query_logs SET executed_at = executed_at - %s::interval WHERE {where}",  # noqa: S608
            [interval, *params],
        )
    )


def audit_session_pid() -> int:
    with connections["audit_log"].cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        return cur.fetchone()[0]


def advisory_locks(pid: int) -> int:
    """Advisory locks held by backend `pid`, counted from another session."""

    def count() -> int:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = %s", [pid]
            )
            return cur.fetchone()[0]

    return in_thread(count)


def fallback_record(marker: str, **overrides) -> dict:
    """A valid fallback line as the wrapper writes it (docs/01 §8), SQL tagged by `marker`."""
    record = {
        "executed_at": timezone.now().isoformat(),
        "tx_batch_uuid": str(uuid.uuid4()),
        "executed_by_user_id": None,
        "sanitized_sql": f"SELECT 1 /* {marker} */",
        "param_count": 0,
        "query_type": "SELECT",
        "tx_status": "COMMITTED",
        "execution_ms": 0.25,
        "source": "cli",
    }
    record.update(overrides)
    return record


def write_lines(path: Path, lines: list) -> list[str]:
    """Append raw lines (dicts are JSON-encoded) to a fallback file; return the lines."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = [x if isinstance(x, str) else json.dumps(x, sort_keys=True) for x in lines]
    with path.open("a", encoding="utf-8") as f:
        f.writelines(line + "\n" for line in text)
    return text


def jsonl_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]
