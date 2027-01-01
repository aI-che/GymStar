"""The six tx_status values and the nested-scope rules of docs/01 §5 [PDF §3.1].

transaction=True: commit/rollback and the autocommit audit_log connection must be real.
"""

import pytest
from django.db import ProgrammingError, connection, connections, transaction

from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.audit.wrapper import QueryAuditLoggerWrapper, classify

from ._audit import logs, plain_atomic, run, statuses

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])


class Boom(Exception):
    pass


def test_autocommit_success_is_committed_without_batch():
    with audit_cli_execution():
        run("SELECT %s::int /* st-auto */", [1])
    assert logs("st-auto") == [("SELECT %s::int /* st-auto */", 1, "SELECT", "COMMITTED", None)]


def test_scope_rows_are_pending_then_committed_with_one_batch():
    with audit_cli_execution():
        with audited_atomic():
            run("SELECT 1 /* st-commit-a */")
            run("SELECT %s, %s /* st-commit-b */", [1, 2])
            inside = statuses("st-commit")
        rows = logs("st-commit")
    assert inside == ["PENDING_TX", "PENDING_TX"]
    assert [r[3] for r in rows] == ["COMMITTED", "COMMITTED"]
    assert [r[1] for r in rows] == [0, 2]
    assert rows[0][4] is not None and rows[0][4] == rows[1][4]


def test_scope_exception_rolls_back_rows():
    with audit_cli_execution(), pytest.raises(Boom), audited_atomic():
        run("SELECT 1 /* st-exc */")
        raise Boom
    assert statuses("st-exc") == ["ROLLED_BACK"]


def test_set_rollback_is_read_before_atomic_exit():
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* st-setrb */")
        transaction.set_rollback(True)
    assert statuses("st-setrb") == ["ROLLED_BACK"]


def test_database_error_is_logged_immediately_as_error():
    with audit_cli_execution(), pytest.raises(ProgrammingError):
        run("SELECT * FROM no_such_table /* st-err */")
    assert logs("st-err") == [
        ("SELECT * FROM no_such_table /* st-err */", 0, "SELECT", "ERROR", None)
    ]


def test_error_inside_scope_keeps_error_and_rolls_back_earlier_rows():
    """TXN-UC-02: failing statement ERROR at once, earlier PENDING_TX → ROLLED_BACK."""
    with audit_cli_execution(), pytest.raises(ProgrammingError), audited_atomic():
        run("SELECT 1 /* st-uc02-ok */")
        try:
            run("SELECT * FROM no_such_table /* st-uc02-bad */")
        finally:
            # default's transaction is aborted now; the audit role can still see the row.
            with connections["audit_log"].cursor() as cur:
                cur.execute("SELECT tx_status FROM query_logs ORDER BY query_id DESC LIMIT 1")
                during = cur.fetchone()
    assert during == ("ERROR",)
    assert statuses("st-uc02-ok") == ["ROLLED_BACK"]
    assert statuses("st-uc02-bad") == ["ERROR"]
    assert logs("st-uc02-ok")[0][4] == logs("st-uc02-bad")[0][4]


def test_plain_atomic_without_scope_is_untracked():
    with audit_cli_execution(), plain_atomic():
        run("SELECT 1 /* st-untracked */")
    assert logs("st-untracked") == [
        ("SELECT 1 /* st-untracked */", 0, "SELECT", "UNTRACKED_TX", None)
    ]


def test_audited_atomic_inside_plain_atomic_raises():
    with audit_cli_execution(), plain_atomic(), pytest.raises(RuntimeError), audited_atomic():
        pass


def test_plain_atomic_inside_scope_is_part_of_the_scope():
    with audit_cli_execution(), audited_atomic(), plain_atomic():
        run("SELECT 1 /* st-inner-plain */")
    assert statuses("st-inner-plain") == ["COMMITTED"]


def test_savepoint_child_rollback_only_rolls_back_child_rows():
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* st-sp-parent */")
        with pytest.raises(Boom), audited_atomic(savepoint=True):
            run("SELECT 1 /* st-sp-child */")
            raise Boom
        run("SELECT 2 /* st-sp-parent-after */")
    parent, child = logs("st-sp-parent */")[0], logs("st-sp-child")[0]
    assert parent[3] == "COMMITTED"
    assert statuses("st-sp-parent-after") == ["COMMITTED"]
    assert child[3] == "ROLLED_BACK"
    assert child[4] != parent[4]


def test_savepoint_child_success_moves_rows_to_parent_batch():
    child_uuid_inside = parent_uuid = None
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* st-mv-parent */")
        with audited_atomic(savepoint=True):
            run("SELECT 1 /* st-mv-child */")
            child_uuid_inside = logs("st-mv-child")[0][4]
        parent_uuid = logs("st-mv-parent")[0][4]
        assert logs("st-mv-child")[0][3:] == ("PENDING_TX", parent_uuid)
    assert child_uuid_inside != parent_uuid
    assert statuses("st-mv-child") == ["COMMITTED"]


def test_non_savepoint_child_reuses_parent_batch():
    same = False
    with audit_cli_execution(), audited_atomic():
        run("SELECT 1 /* st-nosp-parent */")
        with audited_atomic(savepoint=False):
            run("SELECT 1 /* st-nosp-child */")
            same = logs("st-nosp-child")[0][4] == logs("st-nosp-parent")[0][4]
    assert same
    assert statuses("st-nosp-child") == ["COMMITTED"]


def test_non_savepoint_child_failure_rolls_back_whole_scope():
    with audit_cli_execution(), pytest.raises(Boom), audited_atomic():
        run("SELECT 1 /* st-nosp-fail-parent */")
        with audited_atomic(savepoint=False):
            run("SELECT 1 /* st-nosp-fail-child */")
            raise Boom
    assert statuses("st-nosp-fail") == ["ROLLED_BACK", "ROLLED_BACK"]


def test_scope_stack_is_empty_after_scopes():
    from apps.audit.wrapper import scope_stack

    with audit_cli_execution():
        with audited_atomic(), audited_atomic():
            assert len(scope_stack()) == 2
        assert scope_stack() == []


def test_executemany_logs_per_row_param_count():
    with audit_cli_execution(), connection.cursor() as cur:
        cur.executemany("SELECT %s::int + %s::int /* st-many */", [(1, 2), (3, 4), (5, 6)])
    assert logs("st-many") == [
        ("SELECT %s::int + %s::int /* st-many */", 2, "SELECT", "COMMITTED", None)
    ]


def test_executed_by_user_id_comes_from_wrapper():
    with connection.execute_wrapper(QueryAuditLoggerWrapper(user_id=4242, source="test")):
        run("SELECT 1 /* st-user */")
    with connection.cursor() as cur:
        cur.execute(
            "SELECT executed_by_user_id, execution_ms >= 0, executed_at IS NOT NULL"
            " FROM query_logs WHERE sanitized_sql LIKE '%%st-user%%'"
        )
        assert cur.fetchall() == [(4242, True, True)]


def test_queries_outside_wrapper_are_not_logged():
    run("SELECT 1 /* st-nowrapper */")
    assert logs("st-nowrapper") == []


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT 1", "SELECT"),
        ("  insert into t values (%s)", "INSERT"),
        ("UPDATE t SET a = %s", "UPDATE"),
        ("\n\tDELETE FROM t", "DELETE"),
        ("CALL sp_enroll_or_renew_member(%s, %s, %s, %s)", "CALL"),
        ("/* hint */ SELECT 1", "SELECT"),
        ("-- note\nUPDATE t SET a = 1", "UPDATE"),
        ("-- note\rUPDATE t SET a = 1", "UPDATE"),
        ("-- note\r\nDELETE FROM t", "DELETE"),
        ("(SELECT 1) UNION (SELECT 2)", "SELECT"),
        ('SAVEPOINT "s1"', "OTHER"),
        ("WITH x AS (SELECT 1) SELECT * FROM x", "OTHER"),
        ("", "OTHER"),
    ],
)
def test_query_type_is_first_keyword(sql, expected):
    assert classify(sql) == expected


@pytest.mark.django_db(databases=["default", "audit_log"])  # non-transactional on purpose
def test_pytest_wrapping_transaction_is_not_an_untracked_atomic():
    """pytest-django's own test atomic (`_from_testcase`) is transparent: autocommit-style
    statements are COMMITTED and audited_atomic() does not raise RuntimeError."""
    with audit_cli_execution():
        run("SELECT 1 /* st-testcase-auto */")
        with audited_atomic():
            run("SELECT 1 /* st-testcase-scope */")
    with connections["audit_log"].cursor() as cur:  # same test transaction as the writes
        cur.execute("SELECT DISTINCT tx_status FROM query_logs")
        assert cur.fetchall() == [("COMMITTED",)]
        cur.execute("SELECT count(*) FROM query_logs WHERE tx_batch_uuid IS NOT NULL")
        assert cur.fetchone()[0] >= 1
