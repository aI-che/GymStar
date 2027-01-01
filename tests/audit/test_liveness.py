"""Liveness advisory locks and "late truth" (docs/01 §5 transitions, §8)."""

from contextlib import nullcontext, suppress

import pytest
from django.db import ProgrammingError, connection, transaction

from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.audit.wrapper import scope_stack

from ._audit import (
    advisory_locks,
    audit_session_pid,
    in_thread,
    logs,
    plain_atomic,
    run,
    statuses,
)

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


class Boom(Exception):
    pass


def _force_unknown(batch: str) -> None:
    """What audit_reconcile does to a batch whose lock was lost (committed, other session)."""
    in_thread(
        lambda: run(
            "UPDATE query_logs SET tx_status = 'UNKNOWN_INTERRUPTED'"
            " WHERE tx_batch_uuid = %s AND tx_status = 'PENDING_TX'",
            [batch],
        )
    )


@pytest.mark.parametrize("outcome", ["COMMITTED", "ROLLED_BACK"])
def test_late_truth_settles_unknown_rows_and_keeps_terminal_ones(outcome):
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* lt-a */")
        with suppress(ProgrammingError), plain_atomic():
            run("SELECT * FROM no_such_table /* lt-err */")
        run("SELECT 1 /* lt-b */")
        _force_unknown(scope_stack()[-1].uuid)
        assert in_thread(lambda: statuses("lt-a")) == ["UNKNOWN_INTERRUPTED"]
        if outcome == "ROLLED_BACK":
            transaction.set_rollback(True)
    assert statuses("lt-a") == [outcome]
    assert statuses("lt-b") == [outcome]
    assert statuses("lt-err") == ["ERROR"]  # terminal: never rewritten


@pytest.mark.parametrize("child_fails", [False, True])
def test_late_truth_for_a_savepoint_child(child_fails):
    with audit_cli_execution(), audited_atomic():
        parent = scope_stack()[-1].uuid
        run("SELECT 1 /* lt-parent */")
        with pytest.raises(Boom) if child_fails else nullcontext(), audited_atomic():
            run("SELECT 1 /* lt-child */")
            _force_unknown(scope_stack()[-1].uuid)
            if child_fails:
                raise Boom
        if not child_fails:  # back in the parent batch and pending again
            [(_, _, _, status, batch)] = in_thread(lambda: logs("lt-child"))
            assert (status, str(batch)) == ("PENDING_TX", parent)
    assert statuses("lt-parent") == ["COMMITTED"]
    assert statuses("lt-child") == ["ROLLED_BACK" if child_fails else "COMMITTED"]
    assert (str(logs("lt-child")[0][4]) == parent) is not child_fails


@pytest.mark.parametrize("outcome", ["commit", "set_rollback", "exception"])
def test_liveness_locks_are_held_while_open_and_released_after(outcome):
    with audit_cli_execution():
        pid = audit_session_pid()
        with suppress(Boom), audited_atomic():
            run("SELECT 1 /* lk-outer */")
            assert advisory_locks(pid) == 1
            with audited_atomic():  # savepoint child: its own batch, its own lock
                run("SELECT 1 /* lk-child */")
                assert advisory_locks(pid) == 2
            with audited_atomic(savepoint=False):  # shares the parent batch: no new lock
                assert advisory_locks(pid) == 1
            if outcome == "set_rollback":
                transaction.set_rollback(True)
            elif outcome == "exception":
                raise Boom
        assert advisory_locks(pid) == 0


@pytest.mark.django_db(transaction=True, databases=["default"])
def test_audited_atomic_without_auditing_never_touches_audit_log():
    """pytest-django forbids audit_log here: no wrapper, so no liveness lock is taken."""
    with audited_atomic():
        run("SELECT 1")


@pytest.mark.parametrize("nested", [False, True])
def test_unexpected_lock_error_does_not_leak_the_transaction(monkeypatch, nested):
    """M1: a non-database error while taking the liveness lock (e.g. pytest-django's
    "audit_log not allowed" RuntimeError) reaches the caller and closes the atomic block."""
    from apps.audit import liveness

    def explode(cursor, batch_uuid):
        raise RuntimeError("lock backend exploded")

    with audit_cli_execution():
        outer = audited_atomic() if nested else nullcontext()
        with outer:
            depth = len(scope_stack())
            monkeypatch.setattr(liveness, "try_lock", explode)
            with pytest.raises(RuntimeError, match="exploded"), audited_atomic():
                pytest.fail("body must not run")
            monkeypatch.undo()
            assert len(scope_stack()) == depth
            assert connection.in_atomic_block is nested
            run("SELECT 1 /* lk-after-error */")
        assert not connection.in_atomic_block
        assert scope_stack() == []
        with audited_atomic():  # the same thread keeps working normally
            run("SELECT 1 /* lk-next-scope */")
    assert statuses("lk-after-error") == ["COMMITTED"]
    assert statuses("lk-next-scope") == ["COMMITTED"]
