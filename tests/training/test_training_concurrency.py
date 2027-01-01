"""SP 2 under concurrency (docs/04 K36 (2)): the template row is read FOR SHARE, so a clone
never copies a template that is being deleted or changed. At most 2 extra connections."""

import pytest
from django.db import connection

from apps.training.services import TrainingError, clone_workout_program
from tests.memberships._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

ROUNDS = range(10)
CALL = "%CALL sp_clone_workout_program%"


def _outcome(fn):
    def run():
        try:
            return fn()
        except TrainingError as exc:
            return exc.code

    return run


@pytest.mark.parametrize("round_no", ROUNDS)
def test_clone_waits_for_a_template_deletion(make_program, trainer, member, today, round_no):
    template = make_program(slots=3)
    results = run_queued(
        "DELETE FROM workout_programs WHERE program_id = %s",
        [template],
        [_outcome(lambda: clone_workout_program(trainer.pk, member.pk, template, today))],
        CALL,
    )
    assert results == ["template_not_found"]
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM workout_programs")
        assert cur.fetchone() == (0,)


@pytest.mark.parametrize("round_no", ROUNDS)
def test_clone_sees_a_template_turned_into_a_member_program(
    make_program, trainer, member, today, round_no
):
    template = make_program(slots=2)
    results = run_queued(
        "UPDATE workout_programs SET is_template = false, member_id = %s WHERE program_id = %s",
        [member.pk, template],
        [_outcome(lambda: clone_workout_program(trainer.pk, member.pk, template, today))],
        CALL,
    )
    assert results == ["not_a_template"]
