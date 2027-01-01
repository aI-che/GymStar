"""Object-level policies and scoped reads (Kart I; docs/09 "kendi", "kendi üyeleri", docs/04
K39 (4)). "Own members" of a trainer = members with one of the trainer's programs or with an
Attended booking in one of the trainer's classes."""

import itertools
from datetime import time, timedelta
from decimal import Decimal

import pytest

from apps.accounts import policies
from apps.accounts.models import RoleName
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
_seq = itertools.count(1)
DESK = [RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST]


@pytest.fixture
def people(make_user):
    return {r: make_user(r) for r in RoleName.values} | {
        "coach": make_user(RoleName.TRAINER),
        "other_member": make_user(RoleName.MEMBER),
    }


def _class(trainer_id: int, day) -> int:
    room = insert("rooms_facilities", room_name=f"R{next(_seq)}", max_capacity=20)
    return insert("class_schedules", trainer_id=trainer_id, room_id=room, class_title="Spin",
                  category="Cardio", max_participants=10, schedule_date=day,
                  start_time=time(10), end_time=time(11))  # fmt: skip


def _program(trainer_id: int, member_id: int | None) -> int:
    return insert("workout_programs", trainer_id=trainer_id, member_id=member_id,
                  program_name="P", goal="Strength", is_template=member_id is None)  # fmt: skip


def _book(schedule_id: int, member_id: int, status: str) -> None:
    insert("class_bookings", schedule_id=schedule_id, member_id=member_id,
           booking_status=status)  # fmt: skip


# --- own members --------------------------------------------------------------------------


def test_own_members(people, make_user, today):
    coach, m = people["coach"], people[RoleName.MEMBER]
    by_program, by_class, no_show, other_coach = (make_user() for _ in range(4))
    _program(coach.pk, by_program.pk)
    _program(coach.pk, None)  # a template has no member
    past = _class(coach.pk, today - 2 * D)
    _book(past, by_class.pk, "Attended")
    _book(past, no_show.pk, "No_Show")
    _book(_class(people[RoleName.TRAINER].pk, today - 3 * D), other_coach.pk, "Attended")
    assert set(policies.own_member_ids(coach.pk)) == {by_program.pk, by_class.pk}
    assert policies.is_own_member(coach, by_class.pk)
    assert not policies.is_own_member(coach, m.pk)
    assert not policies.is_own_member(people[RoleName.MANAGER], by_class.pk)  # not a trainer


# --- predicates ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("actor", "allowed"),
    [
        (RoleName.MEMBER, True),
        ("other_member", False),
        (RoleName.TRAINER, False),
        *((r, True) for r in DESK),
    ],  # fmt: skip
)
def test_can_act_for_member(people, actor, allowed):
    assert policies.can_act_for_member(people[actor], people[RoleName.MEMBER].pk) is allowed


def test_inactive_actor_is_never_allowed(people):
    desk, member = people[RoleName.RECEPTIONIST], people[RoleName.MEMBER]
    desk.is_active = False
    member.is_active = False
    assert not policies.can_act_for_member(desk, people["other_member"].pk)
    assert not policies.can_act_for_member(member, member.pk)
    assert not policies.can_log_workout(member, member.pk)


@pytest.mark.parametrize(
    ("actor", "allowed"),
    [
        (RoleName.MEMBER, True),
        ("other_member", False),
        (RoleName.TRAINER, False),
        *((r, True) for r in DESK),
    ],  # fmt: skip
)
def test_can_manage_subscription(people, make_sub, today, actor, allowed):
    sub = make_sub(today - D, today + 20 * D, people[RoleName.MEMBER])
    assert policies.can_manage_subscription(people[actor], sub.pk) is allowed


def test_can_manage_unknown_subscription(people):
    assert not policies.can_manage_subscription(people[RoleName.OWNER], 10**12)


@pytest.mark.parametrize(
    ("actor", "allowed"),
    [
        (RoleName.MEMBER, True),
        ("other_member", False),
        (RoleName.TRAINER, False),
        (RoleName.RECEPTIONIST, False),
        (RoleName.OWNER, False),
    ],  # fmt: skip
)
def test_can_log_workout_only_for_oneself(people, actor, allowed):
    assert policies.can_log_workout(people[actor], people[RoleName.MEMBER].pk) is allowed


def test_can_use_pt_session(people):
    coach, m = people["coach"], people[RoleName.MEMBER]
    assert not policies.can_use_pt_session(coach, m.pk)
    _program(coach.pk, m.pk)
    assert policies.can_use_pt_session(coach, m.pk)
    assert not policies.can_use_pt_session(people[RoleName.TRAINER], m.pk)
    assert not policies.can_use_pt_session(m, m.pk)
    assert all(policies.can_use_pt_session(people[r], m.pk) for r in DESK)


def test_can_view_member(people):
    coach, m = people["coach"], people[RoleName.MEMBER]
    assert policies.can_view_member(m, m.pk)
    assert not policies.can_view_member(people["other_member"], m.pk)
    assert all(policies.can_view_member(people[r], m.pk) for r in DESK)
    assert not policies.can_view_member(coach, m.pk)
    _program(coach.pk, m.pk)
    assert policies.can_view_member(coach, m.pk)


# --- scoped reads -------------------------------------------------------------------------


def test_roster_for(people, today):
    coach, other = people["coach"], people[RoleName.TRAINER]
    past = _class(coach.pk, today - 2 * D)
    future = _class(coach.pk, today + 2 * D)
    others = _class(other.pk, today + 3 * D)
    cancelled = _class(other.pk, today + 4 * D)
    insert_cancel = "UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s"
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(insert_cancel, [cancelled])

    def ids(user):
        return set(policies.roster_for(user).values_list("schedule_id", flat=True))

    every = {past, future, others, cancelled}
    assert all(ids(people[r]) == every for r in DESK)
    assert ids(coach) == {past, future}
    assert ids(people[RoleName.MEMBER]) == {future, others}  # future, Scheduled only


def test_pr_volume_for(people, today):
    coach, m, o = people["coach"], people[RoleName.MEMBER], people["other_member"]
    ex = insert("exercises", exercise_name=f"Lift {next(_seq)}", target_muscle_group="Legs")
    for member in (m, o):
        insert("member_workout_logs", member_id=member.pk, exercise_id=ex, sets_completed=1,
               reps_completed=5, weight_kg=Decimal("100"))  # fmt: skip
    _program(coach.pk, m.pk)

    def members(user):
        return set(policies.pr_volume_for(user).values_list("member_id", flat=True))

    assert members(people[RoleName.OWNER]) == members(people[RoleName.MANAGER]) == {m.pk, o.pk}
    assert members(people[RoleName.RECEPTIONIST]) == set()
    assert members(coach) == {m.pk}
    assert members(m) == {m.pk}
    assert members(people[RoleName.TRAINER]) == set()


def test_workout_logs_and_checkins_for(people, make_sub, today):
    coach, m, o = people["coach"], people[RoleName.MEMBER], people["other_member"]
    ex = insert("exercises", exercise_name=f"Row {next(_seq)}", target_muscle_group="Back")
    logs = {u.pk: insert("member_workout_logs", member_id=u.pk, exercise_id=ex,
                         sets_completed=1, reps_completed=5, weight_kg=Decimal("10"))
            for u in (m, o)}  # fmt: skip
    _program(coach.pk, o.pk)

    def log_ids(user):
        return set(policies.workout_logs_for(user).values_list("log_id", flat=True))

    assert log_ids(m) == {logs[m.pk]}
    assert log_ids(coach) == {logs[o.pk]}
    assert log_ids(people[RoleName.MANAGER]) == set(logs.values())
    assert log_ids(people[RoleName.RECEPTIONIST]) == set()

    make_sub(today - D, today + 20 * D, m)
    insert("attendance_checkins", member_id=m.pk, access_method="QR_Pass", checkin_status="x")
    insert("attendance_checkins", member_id=o.pk, access_method="QR_Pass", checkin_status="x")

    def members(user):
        return set(policies.checkins_for(user).values_list("member_id", flat=True))

    assert members(people[RoleName.RECEPTIONIST]) == members(people[RoleName.MANAGER]) == {
        m.pk, o.pk,
    }  # fmt: skip
    assert members(m) == {m.pk}
    assert members(coach) == set()


def test_acting_for_oneself_needs_the_member_role(people, make_sub, today):
    """A trainer is not "the member" even for their own user id."""
    coach = people["coach"]
    assert not policies.can_act_for_member(coach, coach.pk)
    assert not policies.can_log_workout(coach, coach.pk)
    sub = make_sub(today - D, today + 20 * D, coach)  # a row only raw data could create
    assert not policies.can_manage_subscription(coach, sub.pk)
