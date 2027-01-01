"""SQL audit logger (docs/01 §5, service 12): an `execute_wrapper` on connections["default"].

Each statement is recorded as its SQL *template* plus `param_count`; bound values are never
read (NFR-06). The row is written AFTER the statement ran, through the independent
autocommit `audit_log` alias, so it survives a business rollback; if that INSERT fails the
record goes to the JSONL fallback (docs/01 §8).
"""

import logging
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from django.db import DatabaseError, Error, connections
from django.utils import timezone

from . import fallback, liveness
from .models import QueryType, TxStatus
from .sanitize import mask_literals

logger = logging.getLogger(__name__)

AUDIT_ALIAS = "audit_log"
BUSINESS_ALIAS = "default"

# The status UPDATEs below settle PENDING_TX rows, and UNKNOWN_INTERRUPTED rows that
# audit_reconcile marked while the scope was in fact alive (its liveness lock was lost):
# "late truth", docs/01 §5. COMMITTED, ROLLED_BACK, ERROR, UNTRACKED_TX are terminal.

_INSERT = (
    "INSERT INTO query_logs (tx_batch_uuid, executed_by_user_id, sanitized_sql, param_count,"
    " query_type, tx_status, execution_ms) VALUES (%s, %s, %s, %s, %s, %s, %s)"
    " RETURNING query_id"
)
_ROLLBACK_ROWS = (
    "UPDATE query_logs SET tx_status = 'ROLLED_BACK' WHERE query_id = ANY(%s)"
    " AND tx_status IN ('PENDING_TX', 'UNKNOWN_INTERRUPTED')"
)
# A scope settles only the rows IT logged (Scope.row_ids), never "every open row of its
# batch uuid": a row replayed from the JSONL file while the scope was live, or a row whose
# savepoint-rollback UPDATE failed, carries the same uuid but must keep its own fate.
_SET_STATUS = (
    "UPDATE query_logs SET tx_status = %s WHERE query_id = ANY(%s)"
    " AND tx_status IN ('PENDING_TX', 'UNKNOWN_INTERRUPTED')"
)
# A successful savepoint child's rows join the parent batch and are pending again.
_REPOINT = (
    "UPDATE query_logs SET tx_batch_uuid = %s, tx_status = 'PENDING_TX' WHERE query_id = ANY(%s)"
    " AND tx_status IN ('PENDING_TX', 'UNKNOWN_INTERRUPTED')"
)
# Ids per status UPDATE, so each statement fits the audit role's 2 s statement_timeout.
ROWS_PER_STATEMENT = 5000
# Django's savepoint SQL goes through cursor.execute(), so the wrapper sees it.
_SAVEPOINT = re.compile(
    r'\A\s*(SAVEPOINT|ROLLBACK\s+TO\s+SAVEPOINT|RELEASE\s+SAVEPOINT)\s+"?([^"\s]+)"?\s*\Z',
    re.IGNORECASE,
)
# A `--` comment ends at \n or \r, as in PostgreSQL's scanner.
_FIRST_KEYWORD = re.compile(r"\A(?:\s|/\*.*?\*/|--[^\n\r]*|\()*([A-Za-z]+)", re.DOTALL)
_KNOWN_TYPES = frozenset(QueryType.values) - {QueryType.OTHER}

_audit_tls = threading.local()


@dataclass
class AuditRecord:
    """One query_logs row; also the JSONL fallback line (docs/01 §8) minus `source`."""

    tx_batch_uuid: str | None
    executed_by_user_id: int | None
    sanitized_sql: str
    param_count: int
    query_type: str
    tx_status: str
    execution_ms: float
    executed_at: str = field(default_factory=lambda: timezone.now().isoformat())


@dataclass
class Scope:
    """One audited_atomic() level; `uuid` is the tx_batch_uuid of its PENDING_TX rows."""

    uuid: str
    atomic: Any
    row_ids: list[int] = field(default_factory=list)  # PENDING_TX query_ids in this scope
    fallback_rows: list[tuple[AuditRecord, str]] = field(default_factory=list)  # (row, source)
    # Open savepoints issued while this scope was on top: sid -> (len(row_ids), len(fallback))
    savepoints: dict[str, tuple[int, int]] = field(default_factory=dict)
    locked: bool = False  # holds the liveness advisory lock for `uuid` (liveness.py)
    # query_ids whose ROLLBACK TO SAVEPOINT update failed: retried once when the scope ends
    rollback_retry: list[int] = field(default_factory=list)

    def adopt(self, child: "Scope") -> None:
        """Take over a finished child's PENDING_TX rows (they now belong to this scope)."""
        self.row_ids.extend(child.row_ids)
        self.fallback_rows.extend(child.fallback_rows)


def scope_stack() -> list[Scope]:
    """Thread-local `_audit_tls.scope_stack` (docs/01 §5)."""
    stack = getattr(_audit_tls, "scope_stack", None)
    if stack is None:
        stack = _audit_tls.scope_stack = []
    return stack


def reset_scope_stack() -> None:
    _audit_tls.scope_stack = []


def wrapper_active(conn) -> bool:
    """True if this thread's `conn` already has a QueryAuditLoggerWrapper installed."""
    return any(isinstance(w, QueryAuditLoggerWrapper) for w in conn.execute_wrappers)


def classify(sql: str) -> str:
    """First SQL keyword → SELECT/INSERT/UPDATE/DELETE/CALL, anything else OTHER."""
    match = _FIRST_KEYWORD.match(sql)
    keyword = match.group(1).upper() if match else ""
    return keyword if keyword in _KNOWN_TYPES else QueryType.OTHER


def in_untracked_atomic(conn) -> bool:
    """True inside a plain transaction.atomic() that no audited scope owns.

    pytest-django/TestCase wrap each test in atomic blocks marked `_from_testcase`; those are
    treated as transparent, so tests see the same states as production autocommit.

    Relies on Django internals (`atomic_blocks`, `_from_testcase`), verified on the pinned
    Django 5.2; re-check tests/audit/test_states.py and test_savepoints.py on any upgrade."""
    owned = {id(scope.atomic) for scope in scope_stack()}
    blocks = [b for b in conn.atomic_blocks if not getattr(b, "_from_testcase", False)]
    if any(id(b) not in owned for b in blocks):
        return True
    return not conn.in_atomic_block and not conn.get_autocommit()


def _param_count(params, many: bool) -> int:
    if params is None:
        return 0
    if many:
        first = next(iter(params), None)
        return 0 if first is None else len(first)
    return len(params)


def _template(sql) -> str:
    # Composed psycopg SQL objects may embed literals; log only their type, never the text.
    if not isinstance(sql, str):
        return f"/* non-text SQL: {type(sql).__name__} */"
    return mask_literals(sql)


def _discard_if_unusable() -> None:
    """After a django.db.Error on audit_log: close the connection only if it is really
    broken, so the next audit statement reconnects. A still-usable connection is kept, and
    with it the liveness locks of the scopes that are open on it."""
    conn = connections[AUDIT_ALIAS]
    try:
        if conn.connection is not None and not conn.is_usable():
            conn.close()
    except Exception:  # resetting a dead connection must never reach business code
        logger.warning("audit_log connection could not be reset")


def _execute_audit(sql: str, params) -> bool:
    """Run one status UPDATE on audit_log; failures never reach the business code."""
    try:
        with connections[AUDIT_ALIAS].cursor() as cur:
            cur.execute(sql, params)
    except Error:
        # No JSONL line (the row is already in query_logs): it stays PENDING_TX or
        # UNKNOWN_INTERRUPTED and audit_reconcile settles it (docs/01 §8, decision 9).
        _discard_if_unusable()
        logger.warning("query_logs status update failed")
        return False
    return True


def _update_rows(sql: str, lead: list, ids: list[int]) -> bool:
    """Run a status UPDATE for `ids` in chunks of ROWS_PER_STATEMENT; True if all succeeded."""
    ok = True
    for start in range(0, len(ids), ROWS_PER_STATEMENT):
        ok = _execute_audit(sql, [*lead, ids[start : start + ROWS_PER_STATEMENT]]) and ok
    return ok


def lock_scope(scope: Scope) -> None:
    """Take the liveness lock for the scope's batch; never blocks, never raises."""
    try:
        with connections[AUDIT_ALIAS].cursor() as cur:
            scope.locked = liveness.try_lock(cur, scope.uuid)
    except Error:
        _discard_if_unusable()
        logger.warning("audit batch liveness lock could not be taken")
        return
    if not scope.locked:
        logger.warning("audit batch liveness lock is held elsewhere")


def unlock_scope(scope: Scope) -> None:
    if not scope.locked:
        return
    scope.locked = False
    try:
        with connections[AUDIT_ALIAS].cursor() as cur:
            liveness.unlock(cur, scope.uuid)
    except Error:  # a lost connection has already dropped the lock
        _discard_if_unusable()
        logger.warning("audit batch liveness lock could not be released")


def _roll_back_since(scope: Scope, sid: str) -> None:
    """ROLLBACK TO SAVEPOINT sid: rows logged in `scope` since the savepoint → ROLLED_BACK."""
    mark = scope.savepoints.pop(sid, None)
    if mark is None:
        return
    rows, records = scope.row_ids[mark[0] :], scope.fallback_rows[mark[1] :]
    del scope.row_ids[mark[0] :], scope.fallback_rows[mark[1] :]
    if rows and not _update_rows(_ROLLBACK_ROWS, [], rows):
        scope.rollback_retry.extend(rows)  # never left for the scope's COMMITTED
    for record, source in records:
        record.tx_status = TxStatus.ROLLED_BACK
        fallback.append({**asdict(record), "source": source})


def _parse_savepoint(sql) -> tuple[str, str] | None:
    """('SAVEPOINT' | 'ROLLBACK' | 'RELEASE', savepoint id) for Django's savepoint SQL."""
    match = _SAVEPOINT.match(sql) if isinstance(sql, str) else None
    if match is None:
        return None
    return match.group(1).split()[0].upper(), match.group(2)


def write(record: AuditRecord, source: str) -> int | None:
    """INSERT into query_logs via audit_log; on any django.db.Error append to the JSONL file.

    Returns the new query_id, or None if the record went to the fallback file."""
    try:
        with connections[AUDIT_ALIAS].cursor() as cur:
            cur.execute(
                _INSERT,
                [
                    record.tx_batch_uuid,
                    record.executed_by_user_id,
                    record.sanitized_sql,
                    record.param_count,
                    record.query_type,
                    record.tx_status,
                    record.execution_ms,
                ],
            )
            return cur.fetchone()[0]
    except Error:  # DatabaseError or InterfaceError: audit never breaks business (docs/01 §8)
        _discard_if_unusable()
        fallback.append({**asdict(record), "source": source})
        return None


def resolve(scope: Scope, status: str, parent: Scope | None = None) -> None:
    """Close the rows this scope logged: final `status`, or move them to `parent`'s batch.

    A failed UPDATE leaves its rows PENDING_TX (or UNKNOWN_INTERRUPTED) for audit_reconcile;
    no JSONL line is written (docs/01 §8, decision 9)."""
    if scope.rollback_retry:
        _update_rows(_ROLLBACK_ROWS, [], scope.rollback_retry)
        scope.rollback_retry.clear()
    if scope.row_ids:
        if parent is not None:
            _update_rows(_REPOINT, [parent.uuid], scope.row_ids)
        else:
            _update_rows(_SET_STATUS, [status], scope.row_ids)
    if parent is not None:
        parent.adopt(scope)  # fallback rows keep their own batch uuid
        return
    for record, source in scope.fallback_rows:
        record.tx_status = status
        fallback.append({**asdict(record), "source": source})


class QueryAuditLoggerWrapper:
    """`connections["default"].execute_wrapper(QueryAuditLoggerWrapper(user_id, source))`."""

    def __init__(self, user_id: int | None = None, source: str = "web") -> None:
        self.user_id = user_id
        self.source = source

    def __call__(self, execute, sql, params, many, context):
        if many and params is not None:
            params = list(params)  # may be a one-shot iterator; counted once, values unread
        conn = context["connection"]
        stack = scope_stack()
        started = time.perf_counter()
        try:
            result = execute(sql, params, many, context)
        except DatabaseError:
            self._log(sql, params, many, started, TxStatus.ERROR, stack[-1] if stack else None)
            if stack and conn.in_atomic_block:
                # Like transaction.mark_for_rollback_on_error(): a failed statement dooms the
                # scope even if the caller swallows the exception (an inner savepoint that
                # rolls back clears the flag again).
                conn.needs_rollback = True
            raise
        if stack:
            status, scope = TxStatus.PENDING_TX, stack[-1]
        elif in_untracked_atomic(conn):
            status, scope = TxStatus.UNTRACKED_TX, None
        else:
            status, scope = TxStatus.COMMITTED, None
        savepoint = _parse_savepoint(sql) if scope is not None else None
        if scope is not None and savepoint and savepoint[0] == "ROLLBACK":
            # Before logging: the ROLLBACK TO statement itself shares the scope's fate.
            _roll_back_since(scope, savepoint[1])
        self._log(sql, params, many, started, status, scope)
        if scope is not None and savepoint:
            verb, sid = savepoint
            if verb == "SAVEPOINT":  # after logging: the SAVEPOINT row itself stays
                scope.savepoints[sid] = (len(scope.row_ids), len(scope.fallback_rows))
            elif verb == "RELEASE":  # the rows stay pending in this scope
                scope.savepoints.pop(sid, None)
        return result

    def _log(self, sql, params, many, started, status, scope: Scope | None) -> None:
        template = _template(sql)
        record = AuditRecord(
            tx_batch_uuid=scope.uuid if scope else None,
            executed_by_user_id=self.user_id,
            sanitized_sql=template,
            param_count=_param_count(params, many),
            query_type=classify(template),
            tx_status=status,
            execution_ms=round((time.perf_counter() - started) * 1000, 3),
        )
        query_id = write(record, self.source)
        if scope is not None and status == TxStatus.PENDING_TX:
            if query_id is not None:
                scope.row_ids.append(query_id)
            else:
                scope.fallback_rows.append((record, self.source))


def new_scope_uuid() -> str:
    return str(uuid.uuid4())
