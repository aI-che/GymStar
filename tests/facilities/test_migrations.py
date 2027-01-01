"""Hand-written facilities migrations are reversible (RunSQL reverse_sql).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT string_agg(identity_generation, ',' ORDER BY table_name)
               FROM information_schema.columns
               WHERE (table_name, column_name) IN (('attendance_checkins', 'checkin_id'),
                                                   ('rooms_facilities', 'room_id'))"""
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(confdeltype::text, '' ORDER BY conname) FROM pg_constraint
               WHERE contype = 'f' AND conrelid = 'attendance_checkins'::regclass"""
        )
        actions = cur.fetchone()[0]
        cur.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_validate_checkin_membership'"
        )
        triggers = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = 'fn_validate_checkin_membership'")
        return identity, actions, triggers, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_facilities_migrations_reverse_and_reapply():
    full = _state()
    assert full == ("ALWAYS,ALWAYS", "rn", 1, 1)  # member_id RESTRICT, verified_by SET NULL
    call_command("migrate", "facilities", "0001", database="default", verbosity=0)
    try:
        assert _state() == ("BY DEFAULT,BY DEFAULT", "aa", 0, 0)  # Django defaults only
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
