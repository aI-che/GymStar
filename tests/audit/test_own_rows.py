"""A scope settles only the rows IT logged (query_id list), never every open row of its
batch uuid (docs/01 §5): replayed or failed-rollback rows keep their own fate."""

from contextlib import suppress
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import OperationalError, connections

from apps.audit import wrapper
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.audit.wrapper import scope_stack

from ._audit import in_thread, logs, plain_atomic, run, statuses

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

_DENIED = "UPDATE query_logs SET sanitized_sql = 'x' WHERE query_id = ANY(%s)"  # audit role: no


class Boom(Exception):
    pass


def _replay_elsewhere() -> None:
    in_thread(lambda: call_command("audit_replay_fallback", stdout=StringIO()))


def _broken_cursor(*args, **kwargs):
    raise OperationalError("simulated audit_log outage")


def test_failed_savepoint_rollback_update_is_never_committed(monkeypatch):
    """B1a: the ROLLED_BACK update fails twice (at ROLLBACK TO and the retry at exit): the
    row stays PENDING_TX for reconcile; the scope's COMMITTED must not reach it."""
    monkeypatch.setattr(wrapper, "_ROLLBACK_ROWS", _DENIED)
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* own-a-kept */")
        with suppress(Boom), plain_atomic():
            run("SELECT 1 /* own-a-rolled-back */")
            raise Boom
    assert statuses("own-a-kept") == ["COMMITTED"]
    assert statuses("own-a-rolled-back") == ["PENDING_TX"]


def test_failed_savepoint_rollback_update_is_retried_at_scope_exit(monkeypatch):
    real = wrapper._execute_audit
    failed = []

    def fail_first_rollback(sql, params):
        if sql == wrapper._ROLLBACK_ROWS and not failed:
            failed.append(sql)
            return False  # as if the UPDATE had raised
        return real(sql, params)

    monkeypatch.setattr(wrapper, "_execute_audit", fail_first_rollback)
    with audit_cli_execution(), audited_atomic(), suppress(Boom), plain_atomic():
        run("SELECT 1 /* own-retry */")
        raise Boom
    assert failed and statuses("own-retry") == ["ROLLED_BACK"]


def test_row_replayed_while_scope_is_live_keeps_its_own_fate(jsonl, monkeypatch):
    """B1b: R goes to JSONL inside a plain savepoint, is replayed while the scope is still
    open, then the savepoint rolls back and the scope commits: R must end ROLLED_BACK."""
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* own-b-kept */")
        with suppress(Boom), plain_atomic():
            monkeypatch.setattr(connections["audit_log"], "cursor", _broken_cursor)
            run("SELECT 1 /* own-b-r */")
            monkeypatch.undo()
            _replay_elsewhere()
            assert in_thread(lambda: statuses("own-b-r")) == ["PENDING_TX"]
            raise Boom
    _replay_elsewhere()
    _replay_elsewhere()
    assert statuses("own-b-kept") == ["COMMITTED"]
    assert statuses("own-b-r") == ["ROLLED_BACK"]


def test_child_row_replayed_while_child_is_live_stays_single_with_child_uuid(jsonl, monkeypatch):
    """B1c: C (JSONL, child uuid) is replayed while the child is open; the child succeeds and
    moves only ITS logged rows to the parent; C keeps the child uuid, exactly one row."""
    with audit_cli_execution(), audited_atomic():
        parent = scope_stack()[-1].uuid
        with audited_atomic():
            child = scope_stack()[-1].uuid
            monkeypatch.setattr(connections["audit_log"], "cursor", _broken_cursor)
            run("SELECT 1 /* own-c-c */")
            monkeypatch.undo()
            run("SELECT 1 /* own-c-db */")
            _replay_elsewhere()
    _replay_elsewhere()
    [c_row] = logs("own-c-c")
    assert (c_row[3], str(c_row[4])) == ("COMMITTED", child)
    [db_row] = logs("own-c-db")
    assert (db_row[3], str(db_row[4])) == ("COMMITTED", parent)


@pytest.mark.parametrize("child_fails", [False, True])
def test_large_scopes_are_settled_in_bounded_chunks(monkeypatch, child_fails):
    monkeypatch.setattr(wrapper, "ROWS_PER_STATEMENT", 2)
    with audit_cli_execution(), audited_atomic():
        for _ in range(5):
            run("SELECT 1 /* own-chunk-parent */")
        with suppress(Boom), audited_atomic():
            for _ in range(5):
                run("SELECT 1 /* own-chunk-child */")
            if child_fails:
                raise Boom
    assert statuses("own-chunk-parent") == ["COMMITTED"] * 5
    assert statuses("own-chunk-child") == ["ROLLED_BACK" if child_fails else "COMMITTED"] * 5
