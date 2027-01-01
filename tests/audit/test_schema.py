"""query_logs matches docs/02 §1 + §4, and the audit role has exactly the docs/05 grants."""

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import IntegrityError, ProgrammingError, connection, connections

from ._audit import plain_atomic

DOCUMENTED_COLUMNS = {
    "query_id": ("bigint", None, "NO"),
    "tx_batch_uuid": ("uuid", None, "YES"),
    "executed_by_user_id": ("bigint", None, "YES"),
    "sanitized_sql": ("text", None, "NO"),
    "param_count": ("smallint", None, "NO"),
    "query_type": ("character varying", 6, "NO"),
    "tx_status": ("character varying", 20, "NO"),
    "execution_ms": ("numeric", None, "YES"),
    "executed_at": ("timestamp with time zone", None, "NO"),
}
AUDIT_GRANTS = (
    {
        ("INSERT", c)
        for c in (
            "tx_batch_uuid",
            "executed_by_user_id",
            "sanitized_sql",
            "param_count",
            "query_type",
            "tx_status",
            "execution_ms",
        )
    }
    | {("SELECT", c) for c in ("query_id", "tx_batch_uuid", "tx_status", "executed_at")}
    | {("UPDATE", "tx_status"), ("UPDATE", "tx_batch_uuid")}
)


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _audit_grants() -> set[tuple[str, str]]:
    role = settings.DATABASES["audit_log"]["USER"]
    return set(
        _rows(
            """SELECT privilege_type, column_name FROM information_schema.column_privileges
               WHERE table_name = 'query_logs' AND grantee = %s""",
            [role],
        )
    )


@pytest.mark.django_db
def test_columns_match_docs():
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns WHERE table_name = 'query_logs'"""
    )
    assert {name: tuple(rest) for name, *rest in rows} == DOCUMENTED_COLUMNS
    assert _rows(
        """SELECT numeric_precision, numeric_scale, is_identity, identity_generation
           FROM information_schema.columns
           WHERE table_name = 'query_logs' AND column_name IN ('execution_ms', 'query_id')
           ORDER BY column_name"""
    ) == [(10, 3, "NO", None), (64, 0, "YES", "ALWAYS")]


@pytest.mark.django_db
def test_executed_at_defaults_to_now_and_no_foreign_keys():
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = 'query_logs' AND column_name = 'executed_at'"""
    ) == [("now()",)]
    assert _rows(
        "SELECT count(*) FROM pg_constraint WHERE contype = 'f'"
        " AND conrelid = 'query_logs'::regclass"
    ) == [(0,)]


@pytest.mark.django_db
def test_documented_indexes_exist():
    defs = [
        r[0].split(" USING ")[1]
        for r in _rows("SELECT indexdef FROM pg_indexes WHERE tablename = 'query_logs'")
    ]
    assert sorted(defs) == [
        "btree (query_id)",
        "btree (tx_batch_uuid)",
        "btree (tx_status, executed_at)",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("param_count", "-1", "query_logs_param_count_non_negative"),
        ("query_type", "'MERGE'", "query_logs_query_type_valid"),
        ("tx_status", "'DONE'", "query_logs_tx_status_valid"),
        ("execution_ms", "-0.001", "query_logs_execution_ms_non_negative"),
    ],
)
def test_check_constraints(column, value, constraint):
    values = {
        "sanitized_sql": "'SELECT 1'",
        "param_count": "0",
        "query_type": "'SELECT'",
        "tx_status": "'COMMITTED'",
        "execution_ms": "0",
    }
    values[column] = value
    sql = f"INSERT INTO query_logs ({', '.join(values)}) VALUES ({', '.join(values.values())})"  # noqa: S608
    with (
        pytest.raises(IntegrityError, match=constraint),
        plain_atomic(),
        connection.cursor() as cur,
    ):
        cur.execute(sql)


@pytest.mark.django_db
def test_audit_role_has_exactly_documented_grants():
    assert _audit_grants() == AUDIT_GRANTS
    role = settings.DATABASES["audit_log"]["USER"]
    assert (
        _rows(
            """SELECT privilege_type FROM information_schema.table_privileges
           WHERE table_name = 'query_logs' AND grantee = %s""",
            [role],
        )
        == []
    )


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE query_logs SET sanitized_sql = 'x'",
        "UPDATE query_logs SET param_count = 0",
        "DELETE FROM query_logs",
        "TRUNCATE query_logs",
        "SELECT sanitized_sql FROM query_logs",
        "SELECT executed_by_user_id FROM query_logs",
        "INSERT INTO query_logs (sanitized_sql, param_count, query_type, tx_status, executed_at)"
        " VALUES ('x', 0, 'OTHER', 'COMMITTED', now())",
        "SELECT * FROM users",
    ],
)
def test_audit_role_denied(sql):
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        connections["audit_log"].cursor() as cur,
    ):
        cur.execute(sql)


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_audit_role_allowed_insert_select_update_status():
    with connections["audit_log"].cursor() as cur:
        cur.execute(
            """INSERT INTO query_logs (tx_batch_uuid, executed_by_user_id, sanitized_sql,
                   param_count, query_type, tx_status, execution_ms)
               VALUES (gen_random_uuid(), NULL, 'SELECT 1', 0, 'SELECT', 'PENDING_TX', 0.1)
               RETURNING query_id"""
        )
        qid = cur.fetchone()[0]
        cur.execute(
            "UPDATE query_logs SET tx_status = 'COMMITTED', tx_batch_uuid = NULL"
            " WHERE query_id = %s AND executed_at < now() + interval '1 hour'",
            [qid],
        )
        assert cur.rowcount == 1


@pytest.mark.django_db(transaction=True)
def test_grant_migration_is_reversible():
    call_command("migrate", "audit", "0002", database="default", verbosity=0)
    try:
        assert _audit_grants() == set()
    finally:
        call_command("migrate", "audit", database="default", verbosity=0)
    assert _audit_grants() == AUDIT_GRANTS
