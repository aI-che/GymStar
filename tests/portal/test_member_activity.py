"""L1b member portal (docs/04 K40): classes (TXN-UC-02 book / cancel, HTMX partials) and
workouts (TXN-UC-03 log_workout, programs, View 3)."""

import itertools
from datetime import time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import RoleName
from tests.portal.conftest import get, post
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)
HX: dict[str, Any] = {"HTTP_HX_REQUEST": "true"}
_seq = itertools.count(1)


@pytest.fixture
def member(client_for, make_sub, make_plan, today):
    client, user = client_for(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 60 * D, user, plan=make_plan(max_classes_per_week=2))
    return client, user


@pytest.fixture
def coach(make_user):
    return make_user(RoleName.TRAINER)


def _class(coach, day, title="Spin", capacity=10, status="Scheduled") -> int:
    room = insert("rooms_facilities", room_name=f"Room {next(_seq)}", max_capacity=20)
    sid = insert("class_schedules", trainer_id=coach.pk, room_id=room, class_title=title,
                 category="Cardio", max_participants=capacity, schedule_date=day,
                 start_time=time(10), end_time=time(11))  # fmt: skip
    if status != "Scheduled":
        with connection.cursor() as cur:
            cur.execute("UPDATE class_schedules SET status = %s WHERE schedule_id = %s",
                        [status, sid])  # fmt: skip
    return sid


def _status(sid: int, member_id: int):
    with connection.cursor() as cur:
        cur.execute("SELECT booking_status FROM class_bookings WHERE schedule_id = %s"
                    " AND member_id = %s", [sid, member_id])  # fmt: skip
        row = cur.fetchone()
    return row and row[0]


# --- classes --------------------------------------------------------------------------------


def test_classes_page_lists_upcoming_scheduled_classes(member, coach, today):
    client, _ = member
    _class(coach, today + 2 * D, "Morning Spin")
    _class(coach, today - 2 * D, "Old Yoga")
    _class(coach, today + 3 * D, "Gone Pilates", status="Cancelled")
    body = get(client, reverse("member_classes")).content.decode()
    assert "Morning Spin" in body
    assert "Old Yoga" not in body and "Gone Pilates" not in body


def test_book_and_cancel_with_htmx(member, coach, today):
    client, user = member
    sid = _class(coach, today + 2 * D)
    response = post(client, reverse("member_book", args=[sid]), **HX)
    assert response.status_code == 200
    body = response.content.decode()
    assert "<html" not in body  # a partial
    assert "Booked" in body and reverse("member_cancel", args=[sid]) in body
    assert _status(sid, user.pk) == "Booked"
    assert 'id="my-bookings"' in body and 'hx-swap-oob="true"' in body  # side list refreshed
    response = post(client, reverse("member_cancel", args=[sid]), **HX)
    assert reverse("member_book", args=[sid]) in response.content.decode()
    assert _status(sid, user.pk) == "Cancelled"


def test_book_without_htmx_redirects_with_a_message(member, coach, today):
    client, user = member
    sid = _class(coach, today + 2 * D)
    response = post(client, reverse("member_book", args=[sid]), follow=True)
    assert "You are booked" in response.content.decode()
    assert _status(sid, user.pk) == "Booked"


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("full", "This class is full."),
        ("quota", "weekly class limit"),
        ("double", "already have a place"),
    ],  # fmt: skip
)
def test_booking_refusals_are_explained(member, coach, today, make_user, make_sub, setup,
                                        message):  # fmt: skip
    client, user = member
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    sid = _class(coach, monday + D, capacity=1)
    if setup == "full":
        other = make_user(RoleName.MEMBER)
        make_sub(today - D, today + 60 * D, other)
        insert("class_bookings", schedule_id=sid, member_id=other.pk, booking_status="Booked")
    elif setup == "quota":
        for n in (2, 3):  # the week's two allowed classes (day 1 already has a class)
            post(client, reverse("member_book", args=[_class(coach, monday + n * D)]))
        sid = _class(coach, monday + 4 * D)
    else:
        post(client, reverse("member_book", args=[sid]))
    response = post(client, reverse("member_book", args=[sid]), **HX)
    assert response.status_code == 200
    assert message in response.content.decode()


def test_my_bookings_show_a_cancelled_class(member, coach, today):
    """G note: a booking of a cancelled class is shown as "class cancelled"."""
    client, user = member
    sid = _class(coach, today + 2 * D, "Evening Box")
    post(client, reverse("member_book", args=[sid]))
    with connection.cursor() as cur:
        cur.execute("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s", [sid])
    body = get(client, reverse("member_classes")).content.decode()
    assert "Evening Box" in body and "Class cancelled" in body


def test_my_bookings_show_readable_attendance(member, coach, today):
    """Walkthrough 2026-11-17: the member list showed the raw value `No_Show`."""
    client, user = member
    sid = _class(coach, today - 3 * D, "Morning Row")
    insert("class_bookings", schedule_id=sid, member_id=user.pk, booking_status="No_Show")
    body = get(client, reverse("member_classes")).content.decode()
    assert "Morning Row" in body and "No show" in body and "No_Show" not in body


def test_other_roles_cannot_use_member_classes(client_for, coach, today):
    sid = _class(coach, today + 2 * D)
    client, _ = client_for(RoleName.TRAINER)
    assert post(client, reverse("member_book", args=[sid])).status_code == 403


# --- workouts -------------------------------------------------------------------------------


@pytest.fixture
def exercise():
    return insert("exercises", exercise_name=f"Bench {next(_seq)}", target_muscle_group="Chest")


def test_log_a_workout(member, exercise, today):
    client, user = member
    response = post(client, reverse("member_workouts"), {
        "exercise": exercise, "sets_completed": 3, "reps_completed": 8, "weight_kg": "105.5",
        "rpe": "8.5", "member_comment": "Solid",
    })  # fmt: skip
    assert response.status_code == 302
    with connection.cursor() as cur:
        cur.execute("SELECT member_id, sets_completed, weight_kg, rpe, performed_date"
                    " FROM member_workout_logs")  # fmt: skip
        assert cur.fetchall() == [(user.pk, 3, Decimal("105.50"), Decimal("8.5"), today)]
    body = get(client, reverse("member_workouts")).content.decode()
    assert "Solid" in body and "105.5" in body  # recent log + PR table


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"weight_kg": "10.005"}, "decimal places"),
        ({"sets_completed": 0}, "greater than"),
        ({"rpe": "11"}, "less than"),
        ({"performed_date": "2999-01-01"}, "future"),
    ],  # fmt: skip
)
def test_log_refusals(member, exercise, changes, fragment):
    client, _ = member
    data = {"exercise": exercise, "sets_completed": 3, "reps_completed": 8,
            "weight_kg": "50"} | changes  # fmt: skip
    response = post(client, reverse("member_workouts"), data)
    assert response.status_code == 200
    assert fragment in response.content.decode().lower()
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM member_workout_logs")
        assert cur.fetchone() == (0,)


def test_program_choice_is_only_my_programs(member, exercise, coach, make_user):
    client, user = member
    mine = insert("workout_programs", trainer_id=coach.pk, member_id=user.pk,
                  program_name="My Block", goal="Strength", is_template=False)  # fmt: skip
    insert("workout_programs", trainer_id=coach.pk, member_id=make_user().pk,
           program_name="Their Block", goal="Strength", is_template=False)  # fmt: skip
    body = get(client, reverse("member_workouts")).content.decode()
    assert "My Block" in body and "Their Block" not in body
    post(client, reverse("member_workouts"), {"exercise": exercise, "sets_completed": 1,
                                               "reps_completed": 5, "weight_kg": "20",
                                               "program": mine})  # fmt: skip
    with connection.cursor() as cur:
        cur.execute("SELECT program_id FROM member_workout_logs")
        assert cur.fetchone() == (mine,)


def test_trainer_feedback_is_shown(member, exercise, coach):
    client, user = member
    insert("member_workout_logs", member_id=user.pk, exercise_id=exercise, sets_completed=1,
           reps_completed=5, weight_kg=Decimal("40"), trainer_feedback="Brace harder")  # fmt: skip
    assert "Brace harder" in get(client, reverse("member_workouts")).content.decode()


def test_pages_show_only_my_own_rows(member, exercise, coach, make_user, make_sub, today):
    """docs/09 "kendi": another member's logs, PRs and bookings never appear."""
    client, user = member
    other = make_user(RoleName.MEMBER)
    make_sub(today - D, today + 60 * D, other)
    insert("member_workout_logs", member_id=other.pk, exercise_id=exercise, sets_completed=1,
           reps_completed=5, weight_kg=Decimal("77.25"), member_comment="Not yours")  # fmt: skip
    sid = _class(coach, today + 2 * D, "Their Private Class")
    insert("class_bookings", schedule_id=sid, member_id=other.pk, booking_status="Booked")
    with connection.cursor() as cur:  # hide it from "Upcoming" so only "My bookings" could show it
        cur.execute("UPDATE class_schedules SET status = 'Cancelled' WHERE schedule_id = %s",
                    [sid])  # fmt: skip
    workouts = get(client, reverse("member_workouts")).content.decode()
    assert "Not yours" not in workouts and "77.25" not in workouts
    assert "Their Private Class" not in get(client, reverse("member_classes")).content.decode()
