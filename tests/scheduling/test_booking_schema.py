"""Catalog checks: class_bookings, Trigger 1/2 and View 2 match docs/02 and K35."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

COLUMNS = {
    "booking_id": ("bigint", None, "NO"),
    "schedule_id": ("bigint", None, "NO"),
    "member_id": ("bigint", None, "NO"),
    "booking_status": ("character varying", 10, "NO"),
    "booked_at": ("timestamp with time zone", None, "NO"),
    "checked_in_at": ("timestamp with time zone", None, "YES"),
}
VIEW_COLUMNS = [
    ("schedule_id", "bigint"),
    ("schedule_date", "date"),
    ("start_time", "time without time zone"),
    ("end_time", "time without time zone"),
    ("class_title", "character varying"),
    ("category", "character varying"),
    ("status", "character varying"),
    ("trainer_id", "bigint"),
    ("trainer_first_name", "character varying"),
    ("trainer_last_name", "character varying"),
    ("room_id", "bigint"),
    ("room_name", "character varying"),
    ("max_participants", "smallint"),
    ("current_enrolled", "smallint"),
    ("remaining_capacity", "integer"),
    ("attended_count", "bigint"),
    ("no_show_count", "bigint"),
    ("attendance_rate", "numeric"),
]


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def test_columns_match_docs():
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'class_bookings'"""
    )
    assert {name: tuple(rest) for name, *rest in rows} == COLUMNS


def test_primary_key_is_identity_always():
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = 'class_bookings' AND column_name = 'booking_id'"""
    ) == [("YES", "ALWAYS")]


@pytest.mark.parametrize(
    ("column", "default"),
    [("booking_status", "'Booked'::character varying"), ("booked_at", "now()")],
)
def test_documented_defaults_live_in_the_database(column, default):
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = 'class_bookings' AND column_name = %s""",
        [column],
    ) == [(default,)]


def test_constraints():
    rows = _rows(
        "SELECT conname, contype FROM pg_constraint"
        " WHERE conrelid = 'class_bookings'::regclass AND contype IN ('c', 'u')"
    )
    assert set(rows) == {
        ("class_bookings_status_valid", "c"),
        ("class_bookings_schedule_member_key", "u"),
    }
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_constraint c
           CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
           WHERE c.conname = 'class_bookings_schedule_member_key'"""
    ) == [(["schedule_id", "member_id"],)]


def test_foreign_keys_match_docs():
    """schedule CASCADE (docs/02 §3), member RESTRICT; DEFERRABLE INITIALLY DEFERRED."""
    rows = _rows(
        """SELECT a.attname::text, c.confrelid::regclass::text, c.confdeltype,
                  c.condeferrable AND c.condeferred
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = 'class_bookings'::regclass"""
    )
    assert sorted(rows) == [
        ("member_id", "users", "r", True),
        ("schedule_id", "class_schedules", "c", True),
    ]


def test_member_status_index():
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           WHERE i.indexrelid = 'class_bookings_member_status'::regclass"""
    ) == [(["member_id", "booking_status"],)]


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (
            "trg_check_class_booking_eligibility",
            "BEFORE INSERT OR UPDATE ON public.class_bookings FOR EACH ROW"
            " EXECUTE FUNCTION fn_check_class_booking_eligibility()",
        ),
        (
            "trg_sync_class_enrolled_count",
            "AFTER INSERT OR DELETE OR UPDATE ON public.class_bookings FOR EACH ROW"
            " EXECUTE FUNCTION fn_sync_class_enrolled_count()",
        ),
    ],
)
def test_trigger_definitions(trigger, expected):
    [(definition,)] = _rows(
        "SELECT pg_get_triggerdef(oid) FROM pg_trigger"
        " WHERE tgname = %s AND tgrelid = 'class_bookings'::regclass",
        [trigger],
    )
    assert definition == f"CREATE TRIGGER {trigger} {expected}"


@pytest.mark.parametrize(
    "function", ["fn_check_class_booking_eligibility()", "fn_sync_class_enrolled_count()"]
)
def test_trigger_functions_are_security_invoker(function):
    assert _rows(
        "SELECT prosecdef, prorettype::regtype::text FROM pg_proc WHERE oid = %s::regprocedure",
        [function],
    ) == [(False, "trigger")]


def test_view_2_columns():
    assert (
        _rows(
            """SELECT column_name::text, data_type::text FROM information_schema.columns
               WHERE table_name = 'vw_trainer_daily_roster' ORDER BY ordinal_position"""
        )
        == VIEW_COLUMNS
    )


def test_view_2_has_no_order_by():
    [(definition,)] = _rows("SELECT pg_get_viewdef('vw_trainer_daily_roster'::regclass)")
    assert "ORDER BY" not in definition
