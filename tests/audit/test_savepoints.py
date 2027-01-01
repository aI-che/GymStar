"""Failed scopes, savepoints inside a scope, and per-thread scope stacks (docs/01 §5)."""

import threading
from contextlib import suppress

import pytest
from django.db import ProgrammingError, connection, connections, transaction

from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.audit.wrapper import QueryAuditLoggerWrapper, scope_stack

from ._audit import logs, plain_atomic, run, statuses

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


class Boom(Exception):
    pass


@pytest.fixture
def scratch():
    """A throwaway business table (created/dropped outside any audit wrapper)."""
    run("CREATE TABLE audit_scratch (a int)")
    yield
    run("DROP TABLE audit_scratch")


def _scratch_rows() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM audit_scratch")
        return cur.fetchone()[0]


def test_caught_database_error_marks_scope_failed(scratch):
    with audit_cli_execution(), audited_atomic():
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-caught-ok */", [1])
        with suppress(ProgrammingError):  # swallowed: the scope must still roll back
            run("SELECT * FROM no_such_table /* sp-caught-bad */")
    assert statuses("sp-caught-ok") == ["ROLLED_BACK"]
    assert statuses("sp-caught-bad") == ["ERROR"]
    assert _scratch_rows() == 0


def test_error_caught_by_inner_savepoint_lets_scope_commit(scratch):
    with audit_cli_execution(), audited_atomic():
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-inner-ok */", [1])
        with suppress(ProgrammingError), plain_atomic():
            run("SELECT * FROM no_such_table /* sp-inner-bad */")
    assert statuses("sp-inner-ok") == ["COMMITTED"]
    assert statuses("sp-inner-bad") == ["ERROR"]
    assert _scratch_rows() == 1


def test_plain_savepoint_rollback_inside_scope_rolls_back_only_its_rows(scratch):
    with audit_cli_execution(), audited_atomic():
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-plain-before */", [1])
        with pytest.raises(Boom), plain_atomic():
            run("INSERT INTO audit_scratch VALUES (%s) /* sp-plain-inner */", [2])
            raise Boom
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-plain-after */", [3])
    assert statuses("sp-plain-before") == ["COMMITTED"]
    assert statuses("sp-plain-inner") == ["ROLLED_BACK"]
    assert statuses("sp-plain-after") == ["COMMITTED"]
    assert _scratch_rows() == 2


def test_released_plain_savepoint_keeps_rows(scratch):
    with audit_cli_execution(), audited_atomic(), plain_atomic():
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-released */", [1])
    assert statuses("sp-released") == ["COMMITTED"]


def test_audited_atomic_inside_plain_atomic_inside_scope_raises():
    with audit_cli_execution(), audited_atomic():
        with plain_atomic(), pytest.raises(RuntimeError), audited_atomic():
            pass
        run("SELECT 1 /* sp-after-runtimeerror */")
    assert statuses("sp-after-runtimeerror") == ["COMMITTED"]


def test_each_thread_has_its_own_scope_stack():
    depths: dict[str, int] = {}
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(name: str) -> None:
        try:
            with audit_cli_execution(), audited_atomic():
                barrier.wait(timeout=10)
                depths[name] = len(scope_stack())
                run(f"SELECT 1 /* sp-thread-{name} */")
                barrier.wait(timeout=10)
                if name == "b":
                    transaction.set_rollback(True)
        except BaseException as exc:  # surfaced in the main thread
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(n,)) for n in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert depths == {"a": 1, "b": 1}
    assert statuses("sp-thread-a") == ["COMMITTED"]
    assert statuses("sp-thread-b") == ["ROLLED_BACK"]
    assert scope_stack() == []


def test_rollback_to_savepoint_statement_shares_the_scope_fate(scratch):
    """Rows after the savepoint are ROLLED_BACK; the ROLLBACK TO statement itself (and the
    SAVEPOINT/RELEASE statements) belong to the scope and commit with it."""
    with audit_cli_execution(), audited_atomic():
        run("INSERT INTO audit_scratch VALUES (%s) /* sp-fate-before */", [1])
        with pytest.raises(Boom), plain_atomic():
            run("INSERT INTO audit_scratch VALUES (%s) /* sp-fate-inner */", [2])
            raise Boom
    batch = logs("sp-fate-before")[0][4]
    with connection.cursor() as cur:
        cur.execute(
            "SELECT split_part(sanitized_sql, ' ', 1), tx_status FROM query_logs"
            " WHERE tx_batch_uuid = %s ORDER BY query_id",
            [batch],
        )
        rows = cur.fetchall()
    assert rows == [
        ("INSERT", "COMMITTED"),
        ("SAVEPOINT", "COMMITTED"),
        ("INSERT", "ROLLED_BACK"),
        ("ROLLBACK", "COMMITTED"),
        ("RELEASE", "COMMITTED"),
    ]


def test_audit_cli_execution_cannot_be_nested():
    with audit_cli_execution():
        with pytest.raises(RuntimeError, match="cannot be nested"), audit_cli_execution():
            pass
        run("SELECT 1 /* sp-nested-outer-ok */")
    with (
        connection.execute_wrapper(QueryAuditLoggerWrapper(user_id=None, source="web")),
        pytest.raises(RuntimeError, match="cannot be nested"),
        audit_cli_execution(),
    ):
        pass
    assert statuses("sp-nested-outer-ok") == ["COMMITTED"]


@pytest.mark.django_db(transaction=True, databases=["default"])
def test_audit_cli_execution_inside_an_open_scope_raises():
    with (
        audited_atomic(),
        pytest.raises(RuntimeError, match="cannot be nested"),
        audit_cli_execution(),
    ):
        pass
