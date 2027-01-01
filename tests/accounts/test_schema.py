"""Catalog-level checks: the accounts tables match docs/02 §1 column by column (K8, K22, K24)."""

import pytest
from django.db import ProgrammingError, connection

from ._db import rejected, savepoint

pytestmark = pytest.mark.django_db

DOCUMENTED_COLUMNS = {
    "roles": {
        "role_id": ("bigint", None, "NO"),
        "role_name": ("character varying", 30, "NO"),
        "description": ("text", None, "YES"),
        "can_manage_billing": ("boolean", None, "NO"),
        "can_manage_classes": ("boolean", None, "NO"),
        "can_assign_workouts": ("boolean", None, "NO"),
    },
    "users": {
        "user_id": ("bigint", None, "NO"),
        "role_id": ("bigint", None, "NO"),
        "first_name": ("character varying", 60, "NO"),
        "last_name": ("character varying", 60, "NO"),
        "email": ("character varying", 254, "NO"),
        "password_hash": ("character varying", 128, "NO"),
        "phone": ("character varying", 20, "YES"),
        "gender": ("character varying", 10, "YES"),
        "birth_date": ("date", None, "YES"),
        "is_active": ("boolean", None, "NO"),
        "joined_at": ("timestamp with time zone", None, "NO"),
        "last_login": ("timestamp with time zone", None, "YES"),
        "emergency_contact_name": ("character varying", 120, "YES"),
        "emergency_contact_phone": ("character varying", 20, "YES"),
        "preferred_payment_method": ("character varying", 12, "YES"),
    },
    "trainer_specializations": {
        "spec_id": ("bigint", None, "NO"),
        "trainer_id": ("bigint", None, "NO"),
        "certification_title": ("character varying", 120, "NO"),
        "specialization_area": ("character varying", 30, "NO"),
        "hourly_pt_rate": ("numeric", None, "YES"),
        "bio": ("text", None, "YES"),
    },
}
PRIMARY_KEYS = {"roles": "role_id", "users": "user_id", "trainer_specializations": "spec_id"}


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


@pytest.mark.parametrize("table", sorted(DOCUMENTED_COLUMNS))
def test_columns_match_docs(table):
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = %s""",
        [table],
    )
    assert {name: tuple(rest) for name, *rest in rows} == DOCUMENTED_COLUMNS[table]


def test_password_stored_in_password_hash_column():
    cols = {
        r[0]
        for r in _rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'"
        )
    }
    assert "password_hash" in cols
    assert "password" not in cols
    assert "is_superuser" not in cols  # no PermissionsMixin (K22)


def test_hourly_pt_rate_is_numeric_10_2():
    assert _rows(
        """SELECT numeric_precision, numeric_scale FROM information_schema.columns
           WHERE table_name = 'trainer_specializations' AND column_name = 'hourly_pt_rate'"""
    ) == [(10, 2)]


@pytest.mark.parametrize(("table", "column"), sorted(PRIMARY_KEYS.items()))
def test_primary_key_is_identity_always(table, column):
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [("YES", "ALWAYS")]


def test_explicit_primary_key_value_is_rejected():
    with (
        pytest.raises(ProgrammingError, match="non-DEFAULT value"),
        savepoint(),
        connection.cursor() as cur,
    ):
        cur.execute("INSERT INTO roles (role_id, role_name) VALUES (999, 'Member')")


@pytest.mark.parametrize(
    ("table", "column", "default"),
    [
        ("roles", "can_manage_billing", "false"),
        ("roles", "can_manage_classes", "false"),
        ("roles", "can_assign_workouts", "false"),
        ("users", "is_active", "true"),
        ("users", "joined_at", "now()"),
    ],
)
def test_documented_defaults_live_in_the_database(table, column, default):
    """K24: DB-side DEFAULTs also apply to INSERTs that bypass Django."""
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [(default,)]


def test_raw_insert_gets_database_defaults():
    with connection.cursor() as cur:
        cur.execute(
            """INSERT INTO users (role_id, first_name, last_name, email, password_hash)
               SELECT role_id, 'Raw', 'Insert', 'raw@example.com', '!'
               FROM roles WHERE role_name = 'Member'
               RETURNING is_active, joined_at IS NOT NULL"""
        )
        assert cur.fetchone() == (True, True)


@pytest.mark.parametrize(
    ("table", "column", "ref_table", "action"),
    [
        ("users", "role_id", "roles", "r"),  # ON DELETE RESTRICT
        ("trainer_specializations", "trainer_id", "users", "c"),  # ON DELETE CASCADE
    ],
)
def test_foreign_key_delete_actions_match_docs(table, column, ref_table, action):
    assert _rows(
        """SELECT c.confrelid::regclass::text, c.confdeltype
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
           WHERE c.contype = 'f' AND c.conrelid = %s::regclass AND a.attname = %s""",
        [table, column],
    ) == [(ref_table, action)]


def test_no_null_role_allowed():
    with rejected("role_id"), connection.cursor() as cur:
        cur.execute(
            """INSERT INTO users (first_name, last_name, email, password_hash)
               VALUES ('No', 'Role', 'norole@example.com', '!')"""
        )
