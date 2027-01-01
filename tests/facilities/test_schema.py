"""Catalog checks: rooms_facilities and attendance_checkins match docs/02 §1 (K24, K26)."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

DOCUMENTED_COLUMNS = {
    "rooms_facilities": {
        "room_id": ("bigint", None, "NO"),
        "room_name": ("character varying", 60, "NO"),
        "floor_zone": ("character varying", 30, "YES"),
        "max_capacity": ("smallint", None, "NO"),
        "equipment_summary": ("text", None, "YES"),
        "status": ("character varying", 12, "NO"),
    },
    "attendance_checkins": {
        "checkin_id": ("bigint", None, "NO"),
        "member_id": ("bigint", None, "NO"),
        "verified_by_id": ("bigint", None, "YES"),
        "checkin_time": ("timestamp with time zone", None, "NO"),
        "checkout_time": ("timestamp with time zone", None, "YES"),
        "access_method": ("character varying", 15, "NO"),
        "checkin_status": ("character varying", 20, "NO"),
        "calories_estimated": ("smallint", None, "YES"),
    },
}
CHECKS = {
    "rooms_facilities": {"rooms_max_capacity_positive", "rooms_status_valid"},
    "attendance_checkins": {
        "checkins_checkout_after_checkin",
        "checkins_access_method_valid",
        "checkins_status_valid",
        "checkins_calories_non_negative",
    },
}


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


@pytest.mark.parametrize(
    ("table", "column"), [("rooms_facilities", "room_id"), ("attendance_checkins", "checkin_id")]
)
def test_primary_key_is_identity_always(table, column):
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [("YES", "ALWAYS")]


@pytest.mark.parametrize(
    ("table", "column", "default"),
    [
        ("rooms_facilities", "status", "'Open'::character varying"),
        ("attendance_checkins", "checkin_time", "now()"),
        ("attendance_checkins", "checkin_status", None),  # Trigger 3 always sets it
    ],
)
def test_documented_defaults_live_in_the_database(table, column, default):
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [(default,)]


@pytest.mark.parametrize("table", sorted(CHECKS))
def test_check_constraints(table):
    rows = _rows(
        "SELECT conname FROM pg_constraint WHERE contype = 'c' AND conrelid = %s::regclass",
        [table],
    )
    assert {name for (name,) in rows} == CHECKS[table]


def test_room_name_is_unique():
    assert _rows(
        """SELECT array_agg(a.attname::text)
           FROM pg_index i JOIN pg_attribute a
             ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
           WHERE i.indrelid = 'rooms_facilities'::regclass AND i.indisunique
             AND NOT i.indisprimary"""
    ) == [(["room_name"],)]


def test_foreign_keys_match_docs():
    """member_id RESTRICT, verified_by_id SET NULL (K26), DEFERRABLE INITIALLY DEFERRED."""
    rows = _rows(
        """SELECT a.attname::text, c.confrelid::regclass::text, c.confdeltype,
                  c.condeferrable AND c.condeferred
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = 'attendance_checkins'::regclass"""
    )
    assert sorted(rows) == [
        ("member_id", "users", "r", True),
        ("verified_by_id", "users", "n", True),
    ]


def test_member_fk_name_prefix():
    """check_in() maps a violation of this FK to member_not_found by its name prefix."""
    [(name,)] = _rows(
        """SELECT c.conname FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = 'attendance_checkins'::regclass
             AND a.attname = 'member_id'"""
    )
    assert name.startswith("attendance_checkins_member_id_")
