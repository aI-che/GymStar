"""Catalog checks: class_schedules matches docs/02 §1 and K34 (EXCLUDE ×2, Trigger 5/6)."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

DOCUMENTED_COLUMNS = {
    "schedule_id": ("bigint", None, "NO"),
    "trainer_id": ("bigint", None, "NO"),
    "room_id": ("bigint", None, "NO"),
    "parent_schedule_id": ("bigint", None, "YES"),
    "class_title": ("character varying", 100, "NO"),
    "category": ("character varying", 30, "NO"),
    "schedule_date": ("date", None, "NO"),
    "start_time": ("time without time zone", None, "NO"),
    "end_time": ("time without time zone", None, "NO"),
    "recurrence_rule": ("character varying", 6, "NO"),
    "max_participants": ("smallint", None, "NO"),
    "current_enrolled": ("smallint", None, "NO"),
    "status": ("character varying", 10, "NO"),
}
CHECKS = {
    "class_schedules_end_after_start",
    "class_schedules_recurrence_valid",
    "class_schedules_max_participants_positive",
    "class_schedules_enrolled_in_range",
    "class_schedules_status_valid",
    "class_schedules_parent_needs_weekly",
    "class_schedules_parent_not_self",
}
TSRANGE = "tsrange((schedule_date + start_time), (schedule_date + end_time))"


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def test_columns_match_docs():
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'class_schedules'"""
    )
    assert {name: tuple(rest) for name, *rest in rows} == DOCUMENTED_COLUMNS


def test_primary_key_is_identity_always():
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = 'class_schedules' AND column_name = 'schedule_id'"""
    ) == [("YES", "ALWAYS")]


@pytest.mark.parametrize(
    ("column", "default"),
    [
        ("recurrence_rule", "'NONE'::character varying"),
        ("current_enrolled", "0"),
        ("status", "'Scheduled'::character varying"),
    ],
)
def test_documented_defaults_live_in_the_database(column, default):
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = 'class_schedules' AND column_name = %s""",
        [column],
    ) == [(default,)]


def test_check_constraints():
    rows = _rows(
        "SELECT conname FROM pg_constraint"
        " WHERE contype = 'c' AND conrelid = 'class_schedules'::regclass"
    )
    assert {name for (name,) in rows} == CHECKS


@pytest.mark.parametrize(
    ("name", "column"),
    [
        ("class_schedules_room_no_overlap", "room_id"),
        ("class_schedules_trainer_no_overlap", "trainer_id"),
    ],
)
def test_exclusion_constraints(name, column):
    """K34 (7): gist, '[)' (tsrange's default), Cancelled rows hold no slot. Django's
    negated Q is stored as NOT (=), the same predicate as docs/02's `status <> 'Cancelled'`."""
    [(definition,)] = _rows(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conname = %s AND contype = 'x' AND conrelid = 'class_schedules'::regclass",
        [name],
    )
    assert definition == (
        f"EXCLUDE USING gist ({column} WITH =, {TSRANGE} WITH &&)"
        " WHERE ((NOT ((status)::text = 'Cancelled'::text)))"
    )


def test_foreign_keys_match_docs():
    """trainer and room RESTRICT, parent CASCADE (docs/02 §3), DEFERRABLE INITIALLY DEFERRED."""
    rows = _rows(
        """SELECT a.attname::text, c.confrelid::regclass::text, c.confdeltype,
                  c.condeferrable AND c.condeferred
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = 'class_schedules'::regclass"""
    )
    assert sorted(rows) == [
        ("parent_schedule_id", "class_schedules", "c", True),
        ("room_id", "rooms_facilities", "r", True),
        ("trainer_id", "users", "r", True),
    ]


def test_date_start_index():
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           WHERE i.indexrelid = 'class_schedules_date_start'::regclass"""
    ) == [(["schedule_date", "start_time"],)]


@pytest.mark.parametrize(
    ("trigger", "table", "expected"),
    [
        (
            "trg_check_schedule_room_capacity",
            "class_schedules",
            "BEFORE INSERT OR UPDATE OF room_id, max_participants, schedule_date, start_time,"
            " end_time, status ON public.class_schedules FOR EACH ROW"
            " EXECUTE FUNCTION fn_check_schedule_room_capacity()",
        ),
        (
            "trg_check_room_capacity_reduction",
            "rooms_facilities",
            "BEFORE UPDATE OF max_capacity ON public.rooms_facilities FOR EACH ROW"
            " WHEN ((new.max_capacity < old.max_capacity))"
            " EXECUTE FUNCTION fn_check_room_capacity_reduction()",
        ),
    ],
)
def test_trigger_definitions(trigger, table, expected):
    [(definition,)] = _rows(
        "SELECT pg_get_triggerdef(oid) FROM pg_trigger"
        " WHERE tgname = %s AND tgrelid = %s::regclass",
        [trigger, table],
    )
    assert definition == f"CREATE TRIGGER {trigger} {expected}"


@pytest.mark.parametrize(
    "function", ["fn_check_schedule_room_capacity()", "fn_check_room_capacity_reduction()"]
)
def test_trigger_functions_are_security_invoker(function):
    assert _rows(
        "SELECT prosecdef, prorettype::regtype::text FROM pg_proc WHERE oid = %s::regprocedure",
        [function],
    ) == [(False, "trigger")]
