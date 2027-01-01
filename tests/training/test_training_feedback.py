"""R5 add_trainer_feedback (card H2; docs/02 §5 R5, docs/04 K36 (4)): a trainer writes only
trainer_feedback, and only on logs of their own program or of a member who attended one of
their classes. Refusal order: trainer → log → permission; one conditional UPDATE."""

import itertools
from datetime import time, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import RoleName
from apps.audit.transactions import audit_cli_execution
from apps.training.services import TrainingError, add_trainer_feedback
from tests.training.conftest import insert


def _logged_since(start: int) -> str:
    """SQL templates the audit wrapper wrote after query_id `start`."""
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql FROM query_logs WHERE query_id > %s", [start])
        return " ".join(row[0] for row in cur.fetchall())


def _last_log_id() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT coalesce(max(query_id), 0) FROM query_logs")
        return cur.fetchone()[0]


pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

BIG = 2**63
D = timedelta(days=1)
_seq = itertools.count(1)


def _code(fn, *a, **kw) -> str:
    with pytest.raises(TrainingError) as info:
        fn(*a, **kw)
    return info.value.code


def _row(log_id: int) -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT member_id, exercise_id, program_id, sets_completed, reps_completed,"
            " weight_kg, rpe, member_comment, trainer_feedback"
            " FROM member_workout_logs WHERE log_id = %s",
            [log_id],
        )
        return cur.fetchone()


@pytest.fixture
def make_class(today):
    """A past class of `trainer_id` (raw INSERT; `in_the_past` is only a service rule)."""

    def _make(trainer_id: int) -> int:
        room = insert("rooms_facilities", room_name=f"Room {next(_seq)}", max_capacity=20)
        return insert("class_schedules", trainer_id=trainer_id, room_id=room,
                      class_title="Spin", category="Cardio", max_participants=10,
                      schedule_date=today - 3 * D, start_time=time(10),
                      end_time=time(11))  # fmt: skip

    return _make


def _attend(schedule_id: int, member_id: int, status: str = "Attended") -> None:
    # A non-Booked INSERT skips Trigger 1's eligibility branch (seed path, K35 (3e)).
    insert("class_bookings", schedule_id=schedule_id, member_id=member_id,
           booking_status=status)  # fmt: skip


@pytest.fixture
def own_log(trainer, member, make_program, make_log):
    """A log tied to `trainer`'s program for `member`."""
    return make_log(program_id=make_program(member.pk), member_comment="Heavy")


def test_feedback_on_a_log_of_the_trainers_program(own_log, trainer):
    before = _row(own_log)
    add_trainer_feedback(log_id=own_log, trainer_id=trainer.pk, feedback="Good depth")
    after = _row(own_log)
    assert after[-1] == "Good depth"
    assert after[:-1] == before[:-1]  # no other column changes


def test_feedback_can_be_replaced(own_log, trainer):
    add_trainer_feedback(log_id=own_log, trainer_id=trainer.pk, feedback="First")
    add_trainer_feedback(log_id=own_log, trainer_id=trainer.pk, feedback="Second")
    assert _row(own_log)[-1] == "Second"


def test_feedback_for_a_member_who_attended_the_trainers_class(
    make_user, member, make_log, make_class
):
    coach = make_user(RoleName.TRAINER)
    log = make_log()  # no program
    _attend(make_class(coach.pk), member.pk)
    add_trainer_feedback(log_id=log, trainer_id=coach.pk, feedback="Nice")
    assert _row(log)[-1] == "Nice"


@pytest.mark.parametrize("status", ["No_Show", "Cancelled"])
def test_a_booking_that_was_not_attended_gives_no_right(
    make_user, member, make_log, make_class, status
):
    coach = make_user(RoleName.TRAINER)
    log = make_log()
    _attend(make_class(coach.pk), member.pk, status)
    assert _code(add_trainer_feedback, log_id=log, trainer_id=coach.pk,
                 feedback="x") == "feedback_not_allowed"  # fmt: skip
    assert _row(log)[-1] is None


def test_another_trainers_program_gives_no_right(own_log, make_user):
    other = make_user(RoleName.TRAINER)
    assert _code(add_trainer_feedback, log_id=own_log, trainer_id=other.pk,
                 feedback="x") == "feedback_not_allowed"  # fmt: skip


def test_attended_another_member_gives_no_right(make_user, make_log, make_class):
    coach = make_user(RoleName.TRAINER)
    log = make_log()
    _attend(make_class(coach.pk), make_user(RoleName.MEMBER).pk)
    assert _code(add_trainer_feedback, log_id=log, trainer_id=coach.pk,
                 feedback="x") == "feedback_not_allowed"  # fmt: skip


def test_another_trainers_class_gives_no_right(make_user, member, make_log, make_class):
    coach, other = make_user(RoleName.TRAINER), make_user(RoleName.TRAINER)
    log = make_log()
    _attend(make_class(other.pk), member.pk)
    assert _code(add_trainer_feedback, log_id=log, trainer_id=coach.pk,
                 feedback="x") == "feedback_not_allowed"  # fmt: skip


@pytest.mark.parametrize("role", [RoleName.MANAGER, RoleName.OWNER, RoleName.MEMBER])
def test_only_an_active_trainer(own_log, make_user, role):
    assert _code(add_trainer_feedback, log_id=own_log, trainer_id=make_user(role).pk,
                 feedback="x") == "trainer_not_allowed"  # fmt: skip


def test_inactive_trainer(own_log, trainer):
    trainer.is_active = False
    trainer.save()
    assert _code(add_trainer_feedback, log_id=own_log, trainer_id=trainer.pk,
                 feedback="x") == "trainer_not_allowed"  # fmt: skip


def test_unknown_log(trainer):
    assert _code(add_trainer_feedback, log_id=10**12, trainer_id=trainer.pk,
                 feedback="x") == "log_not_found"  # fmt: skip


def test_refusal_order(make_user, trainer, own_log):
    """trainer → log → permission."""
    manager = make_user(RoleName.MANAGER).pk
    assert _code(add_trainer_feedback, log_id=10**12, trainer_id=manager,
                 feedback="x") == "trainer_not_allowed"  # fmt: skip
    other = make_user(RoleName.TRAINER).pk
    assert _code(add_trainer_feedback, log_id=10**12, trainer_id=other,
                 feedback="x") == "log_not_found"  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"feedback": ""}, "feedback_required"),
        ({"feedback": "   "}, "feedback_required"),
        ({"log_id": BIG}, "log_not_found"),
        ({"trainer_id": -BIG - 1}, "trainer_not_allowed"),
        ({"trainer_id": BIG, "log_id": BIG}, "trainer_not_allowed"),
    ],
)
def test_refusals_without_a_query(own_log, trainer, changes, code):
    args = {"log_id": own_log, "trainer_id": trainer.pk, "feedback": "x"} | changes
    with CaptureQueriesContext(connection) as queries:
        assert _code(add_trainer_feedback, **args) == code
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    "changes",
    [
        {"log_id": True},
        {"log_id": "1"},
        {"trainer_id": 1.0},
        {"feedback": None},
        {"feedback": 3},
    ],  # fmt: skip
)
def test_type_errors(own_log, trainer, changes):
    args = {"log_id": own_log, "trainer_id": trainer.pk, "feedback": "x"} | changes
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        add_trainer_feedback(**args)
    assert queries.captured_queries == []


@pytest.mark.django_db(
    transaction=True, databases=["default", "audit_log"]
)  # wrapper logs only outermost
def test_logs_store_no_values(own_log, trainer):
    """Verify the operation was logged before checking that its values are absent."""
    start = _last_log_id()
    with audit_cli_execution():
        add_trainer_feedback(log_id=own_log, trainer_id=trainer.pk, feedback="Secret note 123")
    logged = _logged_since(start)
    assert "member_workout_logs" in logged  # the update was really logged
    assert "Secret note" not in logged


def test_the_member_and_weight_stay(own_log, trainer, member):
    add_trainer_feedback(log_id=own_log, trainer_id=trainer.pk, feedback="ok")
    row = _row(own_log)
    assert (row[0], row[5]) == (member.pk, Decimal("100.00"))
