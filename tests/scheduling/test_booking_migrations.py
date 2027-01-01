"""Hand-written booking migrations (scheduling 0005–0009) are reversible (K35 (2))."""

import pytest
from django.core.management import call_command
from django.db import connection

TRIGGERS = ["trg_check_class_booking_eligibility", "trg_sync_class_enrolled_count"]
FUNCTIONS = ["fn_check_class_booking_eligibility", "fn_sync_class_enrolled_count"]


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute("SELECT to_regclass('class_bookings') IS NOT NULL")
        if not cur.fetchone()[0]:
            table = None
        else:
            cur.execute(
                """SELECT identity_generation FROM information_schema.columns
                   WHERE table_name = 'class_bookings' AND column_name = 'booking_id'"""
            )
            identity = cur.fetchone()[0]
            cur.execute(
                """SELECT string_agg(a.attname::text || ':' || c.confdeltype::text, ','
                                     ORDER BY a.attname)
                   FROM pg_constraint c
                   JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                   WHERE c.contype = 'f' AND c.conrelid = 'class_bookings'::regclass"""
            )
            table = (identity, cur.fetchone()[0])
        cur.execute("SELECT count(*) FROM pg_trigger WHERE tgname = ANY(%s)", [TRIGGERS])
        triggers = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = ANY(%s)", [FUNCTIONS])
        functions = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_views WHERE viewname = 'vw_trainer_daily_roster'")
        return table, triggers, functions, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_booking_migrations_reverse_and_reapply():
    full = _state()
    assert full == (("ALWAYS", "member_id:r,schedule_id:c"), 2, 2, 1)
    call_command("migrate", "scheduling", "0005", database="default", verbosity=0)
    try:
        assert _state() == (("BY DEFAULT", "member_id:a,schedule_id:a"), 0, 0, 0)
        call_command("migrate", "scheduling", "0004", database="default", verbosity=0)
        assert _state() == (None, 0, 0, 0)  # F's state: no bookings table
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
