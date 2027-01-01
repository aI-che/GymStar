"""Move JSONL fallback records into query_logs (docs/01 §8). Not audited itself.

Uses the `default` (owner) connection: the audit role may not INSERT `executed_at` or
SELECT `sanitized_sql` (docs/05), but replay must keep the original timestamp and match
rows by (tx_batch_uuid, executed_at, SQL hash).

1. Claim: under the fallback append lock every fallback file moves to `<log>.claimed/`
   (leftovers of an interrupted run are processed again; that is safe, see 3).
2. One DB transaction; every line in its own savepoint. A line that is not a valid record
   or that PostgreSQL rejects (DataError/IntegrityError) is quarantined with a reason and
   the run continues. A connection error (OperationalError/InterfaceError) aborts the run:
   everything rolls back, nothing is archived, the next run starts over.
3. Idempotent: an existing row is never duplicated; a PENDING_TX or UNKNOWN_INTERRUPTED
   row is only advanced by a later terminal status line ("late truth", docs/01 §5).
4. After COMMIT: quarantine files are (re)written, claimed files move to `<log>.archive/`.
"""

import hashlib
import json
import math
import uuid
from collections import Counter
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path
from typing import cast

from django.core.management.base import BaseCommand, CommandError
from django.db import (
    DataError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    connections,
    transaction,
)

from apps.audit import fallback
from apps.audit.models import QueryType, TxStatus
from apps.audit.wrapper import BUSINESS_ALIAS

_FIND = (
    "SELECT query_id, tx_status FROM query_logs"
    " WHERE tx_batch_uuid IS NOT DISTINCT FROM %s::uuid AND executed_at = %s::timestamptz"
    " AND md5(sanitized_sql) = %s"
)
_INSERT = (
    "INSERT INTO query_logs (tx_batch_uuid, executed_by_user_id, sanitized_sql, param_count,"
    " query_type, tx_status, execution_ms, executed_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
_ADVANCE = "UPDATE query_logs SET tx_status = %s WHERE query_id = %s"
_FIELDS = (
    "tx_batch_uuid",
    "executed_by_user_id",
    "sanitized_sql",
    "param_count",
    "query_type",
    "tx_status",
    "execution_ms",
    "executed_at",
)
SMALLINT_MAX = 32767
# Statuses the wrapper writes to the fallback file; UNKNOWN_INTERRUPTED never comes from it.
_WRITER_STATUSES = frozenset(TxStatus.values) - {TxStatus.UNKNOWN_INTERRUPTED}
_OPEN = frozenset({TxStatus.PENDING_TX, TxStatus.UNKNOWN_INTERRUPTED})
REASONS = (
    "invalid_json",
    "not_an_object",
    "missing_field",
    "bad_type",
    "unknown_tx_status",
    "unknown_query_type",
    "param_count_out_of_range",
    "db_rejected",
)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _types_ok(rec: dict) -> bool:
    batch, user, ms, at = (
        rec["tx_batch_uuid"],
        rec["executed_by_user_id"],
        rec["execution_ms"],
        rec["executed_at"],
    )
    if not all(isinstance(rec[k], str) for k in ("sanitized_sql", "query_type", "tx_status")):
        return False
    if not _is_int(rec["param_count"]) or not (user is None or _is_int(user)):
        return False
    if ms is not None and not ((_is_int(ms) or isinstance(ms, float)) and math.isfinite(ms)):
        return False
    try:
        if batch is not None:
            uuid.UUID(batch)
        if datetime.fromisoformat(at).tzinfo is None:
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def validate(line: str) -> tuple[dict | None, str | None]:
    """(record, None) for a replayable line, else (None, quarantine reason)."""
    try:
        rec = json.loads(line)
    except ValueError:
        return None, "invalid_json"
    if not isinstance(rec, dict):
        return None, "not_an_object"
    if any(key not in rec for key in _FIELDS):
        return None, "missing_field"
    if not _types_ok(rec):
        return None, "bad_type"
    if rec["tx_status"] not in _WRITER_STATUSES:
        return None, "unknown_tx_status"
    if rec["query_type"] not in QueryType.values:
        return None, "unknown_query_type"
    if not 0 <= rec["param_count"] <= SMALLINT_MAX:
        return None, "param_count_out_of_range"
    return rec, None


def _atomic() -> AbstractContextManager[None]:
    return cast(AbstractContextManager[None], transaction.atomic(using=BUSINESS_ALIAS))


def _lines(path: Path) -> list[tuple[int, str]]:
    text = path.read_bytes().decode("utf-8", errors="replace")
    return [(n, line) for n, line in enumerate(text.split("\n"), start=1) if line.strip()]


class Command(BaseCommand):
    help = "Replay the audit fallback JSONL files into query_logs (idempotent)."

    def handle(self, *args, **options) -> None:
        try:
            with fallback.replay_guard():
                counts, archived = self._replay()
        except fallback.LockBusy as exc:  # only replay_guard() raises it: a replay is running
            raise CommandError(str(exc)) from exc
        parts = [f"{k}={counts[k]}" for k in ("inserted", "advanced", "already_present")]
        parts.append(f"quarantined={sum(counts[f'q:{r}'] for r in REASONS)}")
        parts += [f"quarantined[{r}]={counts[f'q:{r}']}" for r in REASONS if counts[f"q:{r}"]]
        parts.append(f"archived_files={archived}")
        self.stdout.write("audit_replay_fallback: " + " ".join(parts))

    def _replay(self) -> tuple[Counter, int]:
        files = fallback.claim()
        counts: Counter = Counter()
        quarantine: dict[str, list[dict]] = {path.name: [] for path in files}
        try:
            with _atomic(), connections[BUSINESS_ALIAS].cursor() as cur:
                for path in files:
                    for lineno, line in _lines(path):
                        reason = self._apply(cur, line, counts)
                        if reason is not None:
                            counts[f"q:{reason}"] += 1
                            quarantine[path.name].append(
                                {
                                    "reason": reason,
                                    "source_file": path.name,
                                    "line_no": lineno,
                                    "line": line,
                                }
                            )
        except (OperationalError, InterfaceError) as exc:
            raise CommandError(
                f"audit_replay_fallback aborted ({type(exc).__name__}): rolled back, nothing"
                " archived; claimed files are replayed on the next run."
            ) from exc
        for path in files:
            if quarantine[path.name]:
                fallback.write_quarantine(path.name, quarantine[path.name])
            fallback.archive(path)
        return counts, len(files)

    @staticmethod
    def _apply(cur, line: str, counts: Counter) -> str | None:
        """Replay one line in its own savepoint; return a quarantine reason or None."""
        rec, reason = validate(line)
        if rec is None:
            return reason
        digest = hashlib.md5(  # noqa: S324 - row identity, not security
            rec["sanitized_sql"].encode(), usedforsecurity=False
        ).hexdigest()
        try:
            with _atomic():
                cur.execute(_FIND, [rec["tx_batch_uuid"], rec["executed_at"], digest])
                found = cur.fetchone()
                if found is None:
                    cur.execute(_INSERT, [rec[key] for key in _FIELDS])
                    counts["inserted"] += 1
                elif found[1] in _OPEN and rec["tx_status"] not in _OPEN:
                    cur.execute(_ADVANCE, [rec["tx_status"], found[0]])
                    counts["advanced"] += 1
                else:
                    counts["already_present"] += 1
        except (DataError, IntegrityError):
            return "db_rejected"
        return None
