"""Hand-written training migrations are reversible (RunSQL reverse_sql, K36 (5)).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection

TABLES = ["exercises", "workout_programs", "program_exercises", "member_workout_logs"]


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT string_agg(identity_generation, ',' ORDER BY table_name)
               FROM information_schema.columns
               WHERE table_name = ANY(%s) AND is_identity = 'YES'""",
            [TABLES],
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(c.conrelid::regclass::text || '.' || a.attname::text || ':'
                                 || c.confdeltype::text, ','
                                 ORDER BY c.conrelid::regclass::text, a.attname)
               FROM pg_constraint c
               JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
               WHERE c.contype = 'f' AND c.conrelid = ANY(%s::regclass[])""",
            [TABLES],
        )
        actions = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = 'sp_clone_workout_program'")
        procedures = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_views WHERE viewname = 'vw_member_pr_and_volume'")
        return identity, actions, procedures, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_training_migrations_reverse_and_reapply():
    full = _state()
    assert full == (
        "ALWAYS,ALWAYS,ALWAYS,ALWAYS",
        "member_workout_logs.exercise_id:r,member_workout_logs.member_id:r,"
        "member_workout_logs.program_id:n,program_exercises.exercise_id:r,"
        "program_exercises.program_id:c,workout_programs.member_id:c,"
        "workout_programs.trainer_id:r",
        1,
        1,
    )
    call_command("migrate", "training", "0001", database="default", verbosity=0)
    try:
        identity, actions, procedures, views = _state()
        assert identity == "BY DEFAULT,BY DEFAULT,BY DEFAULT,BY DEFAULT"
        assert set(a.split(":")[1] for a in actions.split(",")) == {"a"}  # Django's NO ACTION
        assert (procedures, views) == (0, 0)
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
