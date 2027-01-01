"""docs/05 column grants on query_logs for the audit role, applied by migration 0003.

The role name comes from settings.DATABASES["audit_log"]["USER"] and is quoted with
psycopg.sql.Identifier. Role-level limits (CONNECTION LIMIT, statement_timeout) need
CREATEROLE, so they live in db/init/01-init.sh (admin role), not here.
"""

from typing import LiteralString

from django.conf import settings
from psycopg import sql

INSERT_COLUMNS = (
    "tx_batch_uuid",
    "executed_by_user_id",
    "sanitized_sql",
    "param_count",
    "query_type",
    "tx_status",
    "execution_ms",
)
SELECT_COLUMNS = ("query_id", "tx_batch_uuid", "tx_status", "executed_at")
UPDATE_COLUMNS = ("tx_status", "tx_batch_uuid")


_PRIVILEGES: tuple[tuple[LiteralString, tuple[str, ...]], ...] = (
    ("INSERT", INSERT_COLUMNS),
    ("SELECT", SELECT_COLUMNS),
    ("UPDATE", UPDATE_COLUMNS),
)


def _statements(verb: LiteralString, preposition: LiteralString) -> list[sql.Composed]:
    role = sql.Identifier(settings.DATABASES["audit_log"]["USER"])
    template = sql.SQL("{verb} {privilege} ({columns}) ON public.query_logs {prep} {role}")
    return [
        template.format(
            verb=sql.SQL(verb),
            privilege=sql.SQL(privilege),
            columns=sql.SQL(", ").join(map(sql.Identifier, columns)),
            prep=sql.SQL(preposition),
            role=role,
        )
        for privilege, columns in _PRIVILEGES
    ]


def _run(schema_editor, statements: list[sql.Composed]) -> None:
    raw = schema_editor.connection.connection  # psycopg connection, for quoting
    with schema_editor.connection.cursor() as cur:
        for statement in statements:
            cur.execute(statement.as_string(raw))


def grant_audit_privileges(apps, schema_editor) -> None:
    _run(schema_editor, _statements("GRANT", "TO"))


def revoke_audit_privileges(apps, schema_editor) -> None:
    _run(schema_editor, _statements("REVOKE", "FROM"))
