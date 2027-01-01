"""Hand-written scheduling migrations are reversible (RunSQL reverse_sql, K34 (12)).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection

TRIGGERS = ("trg_check_schedule_room_capacity", "trg_check_room_capacity_reduction")
FUNCTIONS = ("fn_check_schedule_room_capacity", "fn_check_room_capacity_reduction")


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT identity_generation FROM information_schema.columns
               WHERE table_name = 'class_schedules' AND column_name = 'schedule_id'"""
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(a.attname::text || ':' || c.confdeltype::text, ','
                                 ORDER BY a.attname)
               FROM pg_constraint c
               JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
               WHERE c.contype = 'f' AND c.conrelid = 'class_schedules'::regclass"""
        )
        actions = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_trigger WHERE tgname = ANY(%s)", [list(TRIGGERS)])
        triggers = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = ANY(%s)", [list(FUNCTIONS)])
        functions = cur.fetchone()[0]
        cur.execute(
            "SELECT count(*) FROM pg_constraint"
            " WHERE contype = 'x' AND conrelid = 'class_schedules'::regclass"
        )
        return identity, actions, triggers, functions, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_scheduling_migrations_reverse_and_reapply():
    full = _state()
    assert full == ("ALWAYS", "parent_schedule_id:c,room_id:r,trainer_id:r", 2, 2, 2)
    call_command("migrate", "scheduling", "0001", database="default", verbosity=0)
    try:  # Django's defaults; the EXCLUDE pair belongs to the model (0001)
        assert _state() == (
            "BY DEFAULT",
            "parent_schedule_id:a,room_id:a,trainer_id:a",
            0,
            0,
            2,
        )
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
