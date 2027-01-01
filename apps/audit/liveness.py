"""Liveness of an audit batch: a session-level advisory lock on the `audit_log` connection.

Every audited_atomic() scope that owns a tx_batch_uuid (the outermost scope and every
savepoint=True child) holds the lock for that uuid while it is open. PostgreSQL drops
session locks when the session ends, so a crashed process releases them by itself.
audit_reconcile tries the same lock on its own session: if it cannot get it the batch is
still running and is skipped (docs/01 §8). No schema change and no extra grant: the
advisory lock functions are executable by PUBLIC (docs/05).

This module is the ONLY place that derives the lock key from a uuid.
"""

_KEY = "hashtextextended(%s::text, 0)"
TRY_LOCK_SQL = f"SELECT pg_try_advisory_lock({_KEY})"
UNLOCK_SQL = f"SELECT pg_advisory_unlock({_KEY})"
LOCK_SQL = f"SELECT pg_advisory_lock({_KEY})"  # blocking; tests only (holds a batch "live")


def try_lock(cursor, batch_uuid: str) -> bool:
    cursor.execute(TRY_LOCK_SQL, [str(batch_uuid)])
    return bool(cursor.fetchone()[0])


def unlock(cursor, batch_uuid: str) -> None:
    cursor.execute(UNLOCK_SQL, [str(batch_uuid)])
    cursor.fetchone()
