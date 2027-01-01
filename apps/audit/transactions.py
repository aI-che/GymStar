"""audited_atomic() and audit_cli_execution() (docs/01 §5 nested-scope rules, §8)."""

import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Literal

from django.db import connections, transaction

from .models import TxStatus
from .wrapper import (
    BUSINESS_ALIAS,
    QueryAuditLoggerWrapper,
    Scope,
    in_untracked_atomic,
    lock_scope,
    new_scope_uuid,
    reset_scope_stack,
    resolve,
    scope_stack,
    unlock_scope,
    wrapper_active,
)


class _AuditedAtomic(AbstractContextManager[None]):
    """transaction.atomic() on `default` plus an audit scope on the thread-local stack.

    - outermost scope: new uuid; on exit its open rows become COMMITTED/ROLLED_BACK;
    - savepoint=True child: own uuid; rollback → only its rows ROLLED_BACK, success → its
      rows move to the parent's uuid (PENDING_TX again);
    - savepoint=False child: shares the parent's uuid (no separate PostgreSQL savepoint).

    A scope with its own uuid holds the liveness advisory lock for it while open, but only
    when auditing is active on this thread (docs/01 §8, apps/audit/liveness.py).
    """

    def __init__(self, savepoint: bool) -> None:
        self.savepoint = savepoint
        self.scope: Scope | None = None
        self.parent: Scope | None = None

    def __enter__(self) -> None:
        conn = connections[BUSINESS_ALIAS]
        stack = scope_stack()
        # Also when a plain atomic() sits between this and the nearest audited scope.
        if in_untracked_atomic(conn):
            raise RuntimeError(
                "audited_atomic() cannot run inside a plain, untracked transaction.atomic()."
            )
        self.parent = stack[-1] if stack else None
        reuse = self.parent is not None and not self.savepoint
        atomic = transaction.atomic(using=BUSINESS_ALIAS, savepoint=self.savepoint)
        atomic.__enter__()
        try:
            scope = Scope(
                uuid=self.parent.uuid if reuse and self.parent else new_scope_uuid(),
                atomic=atomic,
            )
            if not reuse and wrapper_active(conn):
                lock_scope(scope)  # swallows django.db.Error; anything else lands below
        except BaseException:
            # Never leak the open transaction/savepoint: __exit__ will not run for us.
            atomic.__exit__(*sys.exc_info())
            raise
        self.scope = scope
        stack.append(scope)

    def __exit__(self, exc_type, exc, tb) -> Literal[False]:  # never swallows an error
        scope = self.scope
        assert scope is not None
        stack = scope_stack()
        if stack and stack[-1] is scope:
            stack.pop()
        # Read the rollback flag BEFORE atomic.__exit__() resets it (docs/01 §5).
        rolled_back = exc_type is not None or transaction.get_rollback(using=BUSINESS_ALIAS)
        try:
            scope.atomic.__exit__(exc_type, exc, tb)
        except BaseException:
            self._finish(scope, rolled_back=True)
            raise
        self._finish(scope, rolled_back)
        return False

    def _finish(self, scope: Scope, rolled_back: bool) -> None:
        try:
            if self.parent is None:
                resolve(scope, TxStatus.ROLLED_BACK if rolled_back else TxStatus.COMMITTED)
            elif self.savepoint:
                if rolled_back:
                    resolve(scope, TxStatus.ROLLED_BACK)
                else:
                    resolve(scope, TxStatus.PENDING_TX, parent=self.parent)
            else:
                # Same uuid as the parent: the parent's exit decides; just hand over bookkeeping.
                self.parent.adopt(scope)
        finally:
            unlock_scope(scope)  # after the status UPDATE: reconcile then finds nothing open


def audited_atomic(savepoint: bool = True) -> _AuditedAtomic:
    """Business transaction boundary; raises RuntimeError inside an untracked atomic()."""
    return _AuditedAtomic(savepoint)


@contextmanager
def audit_cli_execution() -> Iterator[None]:
    """Audit a management command like a request, with executed_by_user_id NULL (docs/01 §8).

    RuntimeError if auditing is already active on this thread (an open scope, or a wrapper
    from the middleware or an enclosing audit_cli_execution()): nesting would log twice and
    reset the enclosing scope stack."""
    conn = connections[BUSINESS_ALIAS]
    if scope_stack() or wrapper_active(conn):
        raise RuntimeError("audit_cli_execution() cannot be nested inside active auditing.")
    reset_scope_stack()
    try:
        with conn.execute_wrapper(QueryAuditLoggerWrapper(user_id=None, source="cli")):
            yield
    finally:
        reset_scope_stack()
