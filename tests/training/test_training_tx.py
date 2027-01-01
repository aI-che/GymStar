"""TXN-UC-03 acceptance (docs/11, row by row) and the audit trail of the training services
(docs/04 K36 (2)–(4)). Real commits: transaction=True."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.audit.sanitize import mask_literals
from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.training.models import MemberPrAndVolume
from apps.training.services import (
    ExerciseSlot,
    TrainingError,
    clone_workout_program,
    create_program,
    log_workout,
)
from tests.audit._audit import in_thread

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
CALL_SQL = "CALL sp_clone_workout_program(%s, %s, %s, %s, %s)"
PROGRAM_SQL = (
    "INSERT INTO workout_programs (trainer_id, member_id, program_name, goal, is_template,"
    " start_date, end_date, trainer_notes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    " RETURNING program_id"
)
SLOTS_SQL = (
    "INSERT INTO program_exercises (program_id, exercise_id, day_of_week, order_index,"
    " target_sets, target_reps, target_rpe, rest_seconds)"
    " SELECT %s, * FROM unnest(%s::bigint[], %s::smallint[], %s::smallint[], %s::smallint[],"
    " %s::smallint[], %s::numeric[], %s::smallint[])"
)
LOG_SQL = (
    "INSERT INTO member_workout_logs (member_id, exercise_id, program_id, sets_completed,"
    " reps_completed, weight_kg, rpe, member_comment)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING log_id"
)
LOG_DATED_SQL = (
    "INSERT INTO member_workout_logs (member_id, exercise_id, program_id, sets_completed,"
    " reps_completed, weight_kg, rpe, member_comment, performed_date)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING log_id"
)


def _logs() -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql, param_count, tx_status FROM query_logs"
            " WHERE sanitized_sql NOT LIKE 'SAVEPOINT%%' AND sanitized_sql NOT LIKE 'RELEASE%%'"
            " ORDER BY query_id"
        )
        return cur.fetchall()


def test_txn_uc_03_clone_log_and_read_the_pr(make_program, make_exercise, trainer, member, today):
    template = make_program(slots=3, trainer_notes="Template")
    bench = make_exercise("Chest", exercise_name="Bench Press")
    with audit_cli_execution():
        with audited_atomic():
            program = clone_workout_program(trainer.pk, member.pk, template, today, None)
            pending = in_thread(_logs)
        log_workout(member_id=member.pk, exercise_id=bench, sets_completed=1, reps_completed=8,
                    weight_kg=Decimal("105.0"), program_id=program)  # fmt: skip
    assert [r for r in pending if r[0] == CALL_SQL] == [(CALL_SQL, 5, "PENDING_TX")]
    assert {r[2] for r in pending} == {"PENDING_TX"}
    rows = _logs()
    assert (CALL_SQL, 5, "COMMITTED") in rows and (LOG_SQL, 8, "COMMITTED") in rows
    assert {r[2] for r in rows} == {"COMMITTED"}
    # The SP's own INSERTs are not rows of their own (one CALL, like the PDF figure).
    assert not any(r[0].startswith(("INSERT INTO workout_programs", "INSERT INTO program_ex"))
                   for r in rows)  # fmt: skip
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM program_exercises WHERE program_id = %s", [program])
        assert cur.fetchone() == (3,)
    pr = MemberPrAndVolume.objects.get(member_id=member.pk, exercise_id=bench)
    assert (pr.personal_record_kg, pr.estimated_1rm_kg) == (Decimal("105.00"), Decimal("133.00"))


def test_clone_refusal_is_error_then_rolled_back(make_program, trainer, member, today):
    program = make_program(member.pk)
    with audit_cli_execution(), pytest.raises(TrainingError):
        clone_workout_program(trainer.pk, member.pk, program, today)
    assert _logs() == [(CALL_SQL, 5, "ERROR")]


def test_create_program_is_one_batch(make_exercise, trainer, member, today):
    eid = make_exercise()
    with audit_cli_execution():
        create_program(trainer_id=trainer.pk, member_id=member.pk, program_name="Secret Plan",
                       goal="Strength", exercises=[ExerciseSlot(eid, 1, 1, 3, 10)],
                       start_date=today, trainer_notes="Private note")  # fmt: skip
    rows = _logs()
    assert [r[1:] for r in rows] == [(4, "COMMITTED"), (8, "COMMITTED"), (8, "COMMITTED")]
    assert [r[0] for r in rows[1:]] == [PROGRAM_SQL, SLOTS_SQL]
    text = " ".join(r[0] for r in rows)
    assert "Secret Plan" not in text and "Private note" not in text


def test_failed_program_leaves_nothing(make_exercise, trainer, today):
    eid = make_exercise()
    with audit_cli_execution(), pytest.raises(TrainingError):
        create_program(trainer_id=trainer.pk, program_name="T", goal="Strength",
                       exercises=[ExerciseSlot(eid + 10_000, 1, 1, 3, 10)])  # fmt: skip
    assert [r[1:] for r in _logs()] == [(4, "ROLLED_BACK")]
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM workout_programs")
        assert cur.fetchone() == (0,)


def test_log_templates(make_exercise, member, today):
    eid = make_exercise()
    with audit_cli_execution():
        log_workout(member_id=member.pk, exercise_id=eid, sets_completed=3, reps_completed=8,
                    weight_kg=50, member_comment="Knee hurt")  # fmt: skip
        log_workout(member_id=member.pk, exercise_id=eid, sets_completed=3, reps_completed=8,
                    weight_kg=50, performed_date=today - D)  # fmt: skip
    rows = _logs()
    assert [r[1:] for r in rows] == [(6, "COMMITTED"), (8, "COMMITTED")] + [
        (6, "COMMITTED"),
        (9, "COMMITTED"),
    ]
    assert (rows[1][0], rows[3][0]) == (LOG_SQL, LOG_DATED_SQL)
    assert rows[0][0] == mask_literals(rows[0][0])  # no literal slipped through unmasked
    assert "Knee hurt" not in " ".join(r[0] for r in rows)
