"""PENDING_TX rows older than 1 hour → UNKNOWN_INTERRUPTED (docs/01 §8, PDF §3.1).

Runs through the audit role (`audit_log`, autocommit) and is not audited itself.

Batch by batch: a batch whose liveness advisory lock (apps/audit/liveness.py) is held by an
open audited_atomic() scope is still running and is skipped, however old its rows are. A
batch whose lock can be taken is dead: its stale PENDING_TX rows are marked in bounded
UPDATEs (each statement must fit the audit role's 2 s statement_timeout) and the lock is
released. Skipped batches are excluded from later rounds, so the loop always ends. Stale
PENDING_TX rows without a batch uuid (never written by the wrapper) are marked as well.
"""

from django.core.management.base import BaseCommand
from django.db import connections

from apps.audit import liveness
from apps.audit.wrapper import AUDIT_ALIAS

BATCHES_PER_ROUND = 100
ROWS_PER_UPDATE = 5000

_CUTOFF = "SELECT now() - interval '1 hour'"
_STALE_BATCHES = (
    "SELECT DISTINCT tx_batch_uuid FROM query_logs"
    " WHERE tx_status = 'PENDING_TX' AND executed_at < %s AND tx_batch_uuid IS NOT NULL"
    " AND NOT (tx_batch_uuid = ANY(%s::uuid[]))"
    " LIMIT %s"
)
_MARK = (
    "UPDATE query_logs SET tx_status = 'UNKNOWN_INTERRUPTED'"
    " WHERE tx_status = 'PENDING_TX' AND query_id IN ("
    "   SELECT query_id FROM query_logs"
    "   WHERE tx_status = 'PENDING_TX' AND executed_at < %s AND {batch}"
    "   LIMIT %s)"
)
_MARK_BATCH = _MARK.format(batch="tx_batch_uuid = %s")
_MARK_NO_BATCH = _MARK.format(batch="tx_batch_uuid IS NULL")


def _mark(cur, sql: str, params: list) -> int:
    """Run a bounded UPDATE until fewer than ROWS_PER_UPDATE rows change."""
    total = 0
    while True:
        cur.execute(sql, [*params, ROWS_PER_UPDATE])
        total += cur.rowcount
        if cur.rowcount < ROWS_PER_UPDATE:
            return total


class Command(BaseCommand):
    help = "Mark PENDING_TX audit rows older than 1 hour of dead batches as UNKNOWN_INTERRUPTED."

    def handle(self, *args, **options) -> None:
        marked = 0
        live: list[str] = []
        with connections[AUDIT_ALIAS].cursor() as cur:
            cur.execute(_CUTOFF)
            cutoff = cur.fetchone()[0]
            while True:
                cur.execute(_STALE_BATCHES, [cutoff, live, BATCHES_PER_ROUND])
                batches = [str(row[0]) for row in cur.fetchall()]
                if not batches:
                    break
                for batch in batches:
                    if not liveness.try_lock(cur, batch):
                        live.append(batch)  # an open scope holds it: still running
                        continue
                    try:
                        marked += _mark(cur, _MARK_BATCH, [cutoff, batch])
                    finally:
                        liveness.unlock(cur, batch)
            marked += _mark(cur, _MARK_NO_BATCH, [cutoff])
        self.stdout.write(
            f"{marked} audit row(s) marked UNKNOWN_INTERRUPTED; "
            f"{len(live)} active batch(es) skipped."
        )
