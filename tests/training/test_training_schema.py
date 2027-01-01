"""Catalog checks: the four training tables, SP 2 and View 3 match docs/02 and K36."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

COLUMNS = {
    "exercises": {
        "exercise_id": ("bigint", None, None, None, "NO"),
        "exercise_name": ("character varying", 120, None, None, "NO"),
        "target_muscle_group": ("character varying", 40, None, None, "NO"),
        "equipment_required": ("character varying", 60, None, None, "YES"),
        "difficulty_level": ("character varying", 12, None, None, "YES"),
        "instructions": ("text", None, None, None, "YES"),
    },
    "workout_programs": {
        "program_id": ("bigint", None, None, None, "NO"),
        "trainer_id": ("bigint", None, None, None, "NO"),
        "member_id": ("bigint", None, None, None, "YES"),
        "program_name": ("character varying", 100, None, None, "NO"),
        "goal": ("character varying", 12, None, None, "NO"),
        "is_template": ("boolean", None, None, None, "NO"),
        "start_date": ("date", None, None, None, "YES"),
        "end_date": ("date", None, None, None, "YES"),
        "trainer_notes": ("text", None, None, None, "YES"),
    },
    "program_exercises": {
        "prog_exercise_id": ("bigint", None, None, None, "NO"),
        "program_id": ("bigint", None, None, None, "NO"),
        "exercise_id": ("bigint", None, None, None, "NO"),
        "day_of_week": ("smallint", None, None, None, "NO"),
        "order_index": ("smallint", None, None, None, "NO"),
        "target_sets": ("smallint", None, None, None, "NO"),
        "target_reps": ("smallint", None, None, None, "NO"),
        "target_rpe": ("numeric", None, 3, 1, "YES"),
        "rest_seconds": ("smallint", None, None, None, "YES"),
    },
    "member_workout_logs": {
        "log_id": ("bigint", None, None, None, "NO"),
        "member_id": ("bigint", None, None, None, "NO"),
        "exercise_id": ("bigint", None, None, None, "NO"),
        "program_id": ("bigint", None, None, None, "YES"),
        "performed_date": ("date", None, None, None, "NO"),
        "sets_completed": ("smallint", None, None, None, "NO"),
        "reps_completed": ("smallint", None, None, None, "NO"),
        "weight_kg": ("numeric", None, 6, 2, "NO"),
        "rpe": ("numeric", None, 3, 1, "YES"),
        "member_comment": ("text", None, None, None, "YES"),
        "trainer_feedback": ("text", None, None, None, "YES"),
    },
}
PRIMARY_KEYS = {
    "exercises": "exercise_id",
    "workout_programs": "program_id",
    "program_exercises": "prog_exercise_id",
    "member_workout_logs": "log_id",
}
CHECKS = {
    "exercises": {"exercises_difficulty_valid"},
    "workout_programs": {
        "workout_programs_goal_valid",
        "workout_programs_end_after_start",
        "workout_programs_template_iff_no_member",
    },
    "program_exercises": {
        "program_exercises_day_of_week_range",
        "program_exercises_order_index_positive",
        "program_exercises_target_sets_positive",
        "program_exercises_target_reps_positive",
        "program_exercises_target_rpe_range",
        "program_exercises_rest_seconds_non_negative",
    },
    "member_workout_logs": {
        "workout_logs_sets_positive",
        "workout_logs_reps_positive",
        "workout_logs_weight_non_negative",
        "workout_logs_rpe_range",
    },
}
# (table, column) -> (referenced table, confdeltype). K36 (1): logs.member RESTRICT.
FOREIGN_KEYS = {
    ("workout_programs", "trainer_id"): ("users", "r"),
    ("workout_programs", "member_id"): ("users", "c"),
    ("program_exercises", "program_id"): ("workout_programs", "c"),
    ("program_exercises", "exercise_id"): ("exercises", "r"),
    ("member_workout_logs", "member_id"): ("users", "r"),
    ("member_workout_logs", "exercise_id"): ("exercises", "r"),
    ("member_workout_logs", "program_id"): ("workout_programs", "n"),
}
VIEW_COLUMNS = [
    ("member_id", "bigint"),
    ("exercise_id", "bigint"),
    ("exercise_name", "character varying"),
    ("target_muscle_group", "character varying"),
    ("personal_record_kg", "numeric"),
    ("estimated_1rm_kg", "numeric"),
    ("total_volume_kg", "numeric"),
    ("muscle_group_volume_kg", "numeric"),
    ("log_count", "bigint"),
    ("last_performed_date", "date"),
]


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


@pytest.mark.parametrize("table", COLUMNS)
def test_columns_match_docs(table):
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length,
                  CASE WHEN data_type = 'numeric' THEN numeric_precision END,
                  CASE WHEN data_type = 'numeric' THEN numeric_scale END, is_nullable
           FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s""",
        [table],
    )
    assert {name: tuple(rest) for name, *rest in rows} == COLUMNS[table]


@pytest.mark.parametrize(("table", "column"), PRIMARY_KEYS.items())
def test_primary_keys_are_identity_always(table, column):
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [("YES", "ALWAYS")]


@pytest.mark.parametrize(
    ("table", "column", "default"),
    [
        ("workout_programs", "is_template", "false"),
        ("member_workout_logs", "performed_date", "fn_local_today()"),
    ],
)
def test_documented_defaults_live_in_the_database(table, column, default):
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [(default,)]


@pytest.mark.parametrize("table", CHECKS)
def test_check_constraints(table):
    rows = _rows(
        "SELECT conname FROM pg_constraint WHERE contype = 'c' AND conrelid = %s::regclass",
        [table],
    )
    assert {name for (name,) in rows} == CHECKS[table]


def _unique_columns(table: str) -> list[list[str]]:
    rows = _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_constraint c
           CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
           WHERE c.contype = 'u' AND c.conrelid = %s::regclass
           GROUP BY c.oid""",
        [table],
    )
    return sorted(cols for (cols,) in rows)


def test_unique_constraints():
    assert _unique_columns("exercises") == [["exercise_name"]]
    assert _unique_columns("program_exercises") == [["program_id", "day_of_week", "order_index"]]


def test_foreign_keys_match_docs():
    rows = _rows(
        """SELECT c.conrelid::regclass::text, a.attname::text, c.confrelid::regclass::text,
                  c.confdeltype, c.condeferrable AND c.condeferred
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
           WHERE c.contype = 'f' AND c.conrelid = ANY(%s::regclass[])""",
        [list(COLUMNS)],
    )
    assert {(t, col): (ref, action) for t, col, ref, action, _ in rows} == FOREIGN_KEYS
    assert all(deferred for *_, deferred in rows)


def test_log_lookup_index():
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           WHERE i.indexrelid = 'workout_logs_member_ex_date'::regclass"""
    ) == [(["member_id", "exercise_id", "performed_date"],)]


def test_sp_2_signature():
    """docs/02 SP 2: PDF signature (C3), INOUT id with a default, SECURITY INVOKER."""
    assert _rows(
        """SELECT prokind, prosecdef, pg_get_function_arguments(oid) FROM pg_proc
           WHERE proname = 'sp_clone_workout_program'"""
    ) == [
        (
            "p",
            False,
            "IN p_trainer_id bigint, IN p_member_id bigint, IN p_template_id bigint,"
            " IN p_start_date date, IN p_notes text,"
            " INOUT p_new_program_id bigint DEFAULT NULL::bigint",
        )
    ]


def test_sp_2_never_commits():
    [(source,)] = _rows("SELECT prosrc FROM pg_proc WHERE proname = 'sp_clone_workout_program'")
    assert "COMMIT" not in source.upper() and "ROLLBACK" not in source.upper()


def test_view_3_columns():
    assert (
        _rows(
            """SELECT column_name::text, data_type::text FROM information_schema.columns
               WHERE table_name = 'vw_member_pr_and_volume' ORDER BY ordinal_position"""
        )
        == VIEW_COLUMNS
    )


def test_view_3_has_no_order_by():
    [(definition,)] = _rows("SELECT pg_get_viewdef('vw_member_pr_and_volume'::regclass)")
    assert "ORDER BY" not in definition.replace("OVER (PARTITION BY", "")
