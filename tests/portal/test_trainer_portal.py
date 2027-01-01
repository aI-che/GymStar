"""L2 trainer portal (docs/04 K40): own classes + attendance (TXN mark_attendance, HTMX rows),
own members + PT session use (R7), workout feedback (R5 / H2), programs (SP 2 clone,
create_program). docs/09: a trainer sees only their own classes and members."""

import itertools
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import RoleName
from tests._clock import local_clock
from tests.portal.conftest import get, post
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)
HX: dict[str, Any] = {"HTTP_HX_REQUEST": "true"}
_seq = itertools.count(1)


def at_local(day: date, hour: int, minute: int = 0) -> str:
    local = datetime(day.year, day.month, day.day, hour, minute)
    return (local - timedelta(hours=3)).replace(tzinfo=UTC).isoformat()


@pytest.fixture
def coach(client_for):
    return client_for(RoleName.TRAINER)


@pytest.fixture
def athlete(make_user, make_sub, today):
    user = make_user(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 60 * D, user)
    return user


def _class(trainer, day, title="Spin") -> int:
    room = insert("rooms_facilities", room_name=f"TRoom {next(_seq)}", max_capacity=20)
    return insert("class_schedules", trainer_id=trainer.pk, room_id=room, class_title=title,
                  category="Cardio", max_participants=10, schedule_date=day,
                  start_time=time(10), end_time=time(11))  # fmt: skip


def _book(sid: int, member_id: int) -> None:
    insert("class_bookings", schedule_id=sid, member_id=member_id, booking_status="Booked")


def _booking_status(sid: int, member_id: int):
    with connection.cursor() as cur:
        cur.execute("SELECT booking_status FROM class_bookings WHERE schedule_id = %s"
                    " AND member_id = %s", [sid, member_id])  # fmt: skip
        return cur.fetchone()[0]


def _exercise(name="Squat") -> int:
    return insert("exercises", exercise_name=f"{name} {next(_seq)}", target_muscle_group="Legs")


def _program(trainer_id, member_id=None, name="Block", **extra) -> int:
    return insert("workout_programs", trainer_id=trainer_id, member_id=member_id,
                  program_name=name, goal="Strength", is_template=member_id is None,
                  **extra)  # fmt: skip


# --- classes + attendance ---------------------------------------------------------------------


def test_classes_lists_only_my_classes(coach, make_user, today):
    client, me = coach
    _class(me, today + 2 * D, "My Spin")
    _class(make_user(RoleName.TRAINER), today + 2 * D, "Their Yoga")
    body = get(client, reverse("trainer_classes")).content.decode()
    assert "My Spin" in body and "Their Yoga" not in body


def test_class_roster_shows_booked_members(coach, athlete, today):
    client, me = coach
    sid = _class(me, today + 7 * D)
    _book(sid, athlete.pk)
    body = get(client, reverse("trainer_class", args=[sid])).content.decode()
    assert athlete.last_name in body


def test_someone_elses_class_is_404(coach, make_user, today):
    client, _ = coach
    sid = _class(make_user(RoleName.TRAINER), today + 2 * D)
    assert get(client, reverse("trainer_class", args=[sid])).status_code == 404


def test_mark_attendance_with_htmx(coach, athlete, today):
    client, me = coach
    day = today + 7 * D
    sid = _class(me, day)
    _book(sid, athlete.pk)
    url = reverse("trainer_mark", args=[sid, athlete.pk])
    with local_clock(at_local(day, 10, 30)):
        response = post(client, url, {"attended": "1"}, **HX)
        assert response.status_code == 200
        assert "<html" not in response.content.decode()
        assert _booking_status(sid, athlete.pk) == "Attended"
        post(client, url, {"attended": "0"}, **HX)
        assert _booking_status(sid, athlete.pk) == "No_Show"


def test_mark_before_start_is_explained(coach, athlete, today):
    client, me = coach
    sid = _class(me, today + 7 * D)
    _book(sid, athlete.pk)
    response = post(client, reverse("trainer_mark", args=[sid, athlete.pk]), {"attended": "1"},
                    **HX)  # fmt: skip
    assert "once the class has started" in response.content.decode()
    assert _booking_status(sid, athlete.pk) == "Booked"


def test_mark_on_someone_elses_class_is_refused(coach, athlete, make_user, today):
    client, _ = coach
    day = today + 7 * D
    sid = _class(make_user(RoleName.TRAINER), day)
    _book(sid, athlete.pk)
    with local_clock(at_local(day, 10, 30)):
        response = post(client, reverse("trainer_mark", args=[sid, athlete.pk]),
                        {"attended": "1"}, **HX)  # fmt: skip
    assert response.status_code == 404
    assert _booking_status(sid, athlete.pk) == "Booked"


# --- members + PT sessions --------------------------------------------------------------------


def _pt(member, sessions: int) -> None:
    with connection.cursor() as cur:
        cur.execute("UPDATE member_subscriptions SET remaining_pt_sessions = %s"
                    " WHERE member_id = %s", [sessions, member.pk])  # fmt: skip


def _remaining(member) -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT remaining_pt_sessions FROM member_subscriptions WHERE member_id = %s",
                    [member.pk])  # fmt: skip
        return cur.fetchone()[0]


def test_members_lists_only_my_members(coach, athlete, make_user):
    client, me = coach
    _program(me.pk, athlete.pk)
    stranger = make_user(RoleName.MEMBER)
    _pt(athlete, 4)
    body = get(client, reverse("trainer_members")).content.decode()
    assert athlete.last_name in body and stranger.last_name not in body
    assert "4" in body


def test_use_pt_session(coach, athlete):
    client, me = coach
    _program(me.pk, athlete.pk)
    _pt(athlete, 2)
    response = post(client, reverse("trainer_pt_session", args=[athlete.pk]), follow=True)
    assert "1 session" in response.content.decode()
    assert _remaining(athlete) == 1


def test_use_pt_session_with_none_left_is_explained(coach, athlete):
    client, me = coach
    _program(me.pk, athlete.pk)
    response = post(client, reverse("trainer_pt_session", args=[athlete.pk]), follow=True)
    assert "no PT sessions left" in response.content.decode()


def test_pt_session_for_a_stranger_is_refused(coach, athlete):
    client, _ = coach
    _pt(athlete, 2)
    assert post(client, reverse("trainer_pt_session", args=[athlete.pk])).status_code == 404
    assert _remaining(athlete) == 2


def test_member_detail_shows_logs_and_takes_feedback(coach, athlete):
    client, me = coach
    program = _program(me.pk, athlete.pk)
    log = insert("member_workout_logs", member_id=athlete.pk, exercise_id=_exercise(),
                 sets_completed=3, reps_completed=5, weight_kg=Decimal("90"),
                 member_comment="Felt heavy", program_id=program)  # fmt: skip
    url = reverse("trainer_member", args=[athlete.pk])
    assert "Felt heavy" in get(client, url).content.decode()
    response = post(client, reverse("trainer_feedback", args=[log]), {"feedback": "Sit deeper"},
                    follow=True)  # fmt: skip
    assert "Sit deeper" in response.content.decode()
    with connection.cursor() as cur:
        cur.execute("SELECT trainer_feedback FROM member_workout_logs WHERE log_id = %s", [log])
        assert cur.fetchone() == ("Sit deeper",)


def test_empty_feedback_is_refused(coach, athlete):
    client, me = coach
    program = _program(me.pk, athlete.pk)
    log = insert("member_workout_logs", member_id=athlete.pk, exercise_id=_exercise(),
                 sets_completed=3, reps_completed=5, weight_kg=Decimal("90"),
                 program_id=program)  # fmt: skip
    response = post(client, reverse("trainer_feedback", args=[log]), {"feedback": "  "},
                    follow=True)  # fmt: skip
    assert "Write some feedback" in response.content.decode()


def test_feedback_form_only_where_r5_allows_it(coach, athlete, today):
    """R5: a log outside the trainer's programs takes feedback only after an attended class."""
    client, me = coach
    program = _program(me.pk, athlete.pk)
    free = insert("member_workout_logs", member_id=athlete.pk, exercise_id=_exercise(),
                  sets_completed=1, reps_completed=5, weight_kg=Decimal("20"))  # fmt: skip
    planned = insert("member_workout_logs", member_id=athlete.pk, exercise_id=_exercise(),
                     sets_completed=1, reps_completed=5, weight_kg=Decimal("20"),
                     program_id=program)  # fmt: skip
    url = reverse("trainer_member", args=[athlete.pk])
    body = get(client, url).content.decode()
    assert reverse("trainer_feedback", args=[planned]) in body
    assert reverse("trainer_feedback", args=[free]) not in body
    day = today + 7 * D
    sid = _class(me, day)
    _book(sid, athlete.pk)
    with local_clock(at_local(day, 10, 30)):
        post(client, reverse("trainer_mark", args=[sid, athlete.pk]), {"attended": "1"})
    assert reverse("trainer_feedback", args=[free]) in get(client, url).content.decode()


def test_stranger_detail_and_feedback_are_refused(coach, athlete):
    client, _ = coach
    log = insert("member_workout_logs", member_id=athlete.pk, exercise_id=_exercise(),
                 sets_completed=3, reps_completed=5, weight_kg=Decimal("90"))  # fmt: skip
    assert get(client, reverse("trainer_member", args=[athlete.pk])).status_code == 404
    response = post(client, reverse("trainer_feedback", args=[log]), {"feedback": "Hi"},
                    follow=True)  # fmt: skip
    assert "cannot give feedback" in response.content.decode()
    with connection.cursor() as cur:
        cur.execute("SELECT trainer_feedback FROM member_workout_logs WHERE log_id = %s", [log])
        assert cur.fetchone() == (None,)


# --- programs ---------------------------------------------------------------------------------


def test_programs_lists_my_programs_and_all_templates(coach, athlete, make_user):
    client, me = coach
    _program(me.pk, athlete.pk, "Mine For Them")
    _program(make_user(RoleName.TRAINER).pk, None, "Shared Template")
    _program(make_user(RoleName.TRAINER).pk, athlete.pk, "Other Coach Plan")
    body = get(client, reverse("trainer_programs")).content.decode()
    assert "Mine For Them" in body and "Shared Template" in body
    assert "Other Coach Plan" not in body


def test_clone_a_template_for_a_member(coach, athlete, today):
    client, me = coach
    template = _program(me.pk, None, "Base Strength")
    insert("program_exercises", program_id=template, exercise_id=_exercise(), day_of_week=1,
           order_index=1, target_sets=5, target_reps=5)  # fmt: skip
    response = post(client, reverse("trainer_programs"), {
        "template": template, "member_email": athlete.email.upper(),
        "start_date": today.isoformat(), "notes": "Week 1",
    })  # fmt: skip
    assert response.status_code == 302
    with connection.cursor() as cur:
        cur.execute("SELECT trainer_id, program_name, trainer_notes, (SELECT count(*) FROM"
                    " program_exercises s WHERE s.program_id = p.program_id)"
                    " FROM workout_programs p WHERE member_id = %s", [athlete.pk])  # fmt: skip
        assert cur.fetchall() == [(me.pk, "Base Strength", "Week 1", 1)]


def test_clone_for_an_unknown_email_is_explained(coach, today):
    client, me = coach
    template = _program(me.pk, None)
    insert("program_exercises", program_id=template, exercise_id=_exercise(), day_of_week=1,
           order_index=1, target_sets=5, target_reps=5)  # fmt: skip
    response = post(client, reverse("trainer_programs"), {
        "template": template, "member_email": "nobody@example.com",
        "start_date": today.isoformat(),
    })  # fmt: skip
    assert response.status_code == 200
    assert "No active member" in response.content.decode()


def test_create_a_program_with_slots(coach, athlete):
    client, me = coach
    squat, press = _exercise(), _exercise("Press")
    response = post(client, reverse("trainer_program_new"), {
        "program_name": "Push Pull", "goal": "Hypertrophy", "member_email": athlete.email,
        "slots-TOTAL_FORMS": "3", "slots-INITIAL_FORMS": "0",
        "slots-0-exercise": squat, "slots-0-day_of_week": "1", "slots-0-order_index": "1",
        "slots-0-target_sets": "4", "slots-0-target_reps": "8",
        "slots-1-exercise": press, "slots-1-day_of_week": "7", "slots-1-order_index": "1",
        "slots-1-target_sets": "3", "slots-1-target_reps": "10", "slots-1-target_rpe": "8.5",
    })  # fmt: skip
    assert response.status_code == 302
    with connection.cursor() as cur:
        cur.execute("SELECT s.day_of_week, s.target_rpe FROM program_exercises s JOIN"
                    " workout_programs p USING (program_id) WHERE p.program_name = 'Push Pull'"
                    " AND p.member_id = %s ORDER BY s.day_of_week", [athlete.pk])  # fmt: skip
        assert cur.fetchall() == [(1, None), (7, Decimal("8.5"))]


def test_create_a_template_without_a_member(coach):
    client, me = coach
    post(client, reverse("trainer_program_new"), {
        "program_name": "Open Template", "goal": "Mobility", "member_email": "",
        "slots-TOTAL_FORMS": "1", "slots-INITIAL_FORMS": "0",
        "slots-0-exercise": _exercise(), "slots-0-day_of_week": "2", "slots-0-order_index": "1",
        "slots-0-target_sets": "3", "slots-0-target_reps": "12",
    })  # fmt: skip
    with connection.cursor() as cur:
        cur.execute("SELECT is_template, trainer_id FROM workout_programs"
                    " WHERE program_name = 'Open Template'")  # fmt: skip
        assert cur.fetchall() == [(True, me.pk)]


@pytest.mark.parametrize(
    ("slot", "fragment"),
    [
        ({}, "at least one exercise"),
        ({"slots-0-day_of_week": "8"}, "less than or equal to 7"),
        ({"slots-1-day_of_week": "1", "slots-1-order_index": "1"}, "same day and position"),
    ],
)
def test_create_program_refusals(coach, slot, fragment):
    client, _ = coach
    data = {"program_name": "Bad", "goal": "Strength", "member_email": "",
            "slots-TOTAL_FORMS": "2", "slots-INITIAL_FORMS": "0"}  # fmt: skip
    if slot:
        ex = _exercise()
        data |= {"slots-0-exercise": ex, "slots-0-day_of_week": "1", "slots-0-order_index": "1",
                 "slots-0-target_sets": "3", "slots-0-target_reps": "5"}  # fmt: skip
        if "slots-1-day_of_week" in slot:
            data |= {"slots-1-exercise": _exercise(), "slots-1-target_sets": "3",
                     "slots-1-target_reps": "5"}  # fmt: skip
        data |= slot
    response = post(client, reverse("trainer_program_new"), data)
    assert response.status_code == 200
    assert fragment in response.content.decode()
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM workout_programs WHERE program_name = 'Bad'")
        assert cur.fetchone() == (0,)


def test_trainer_menu_has_the_l2_pages(coach):
    client, _ = coach
    body = get(client, reverse("trainer_home")).content.decode()
    for name in ("trainer_classes", "trainer_members", "trainer_programs"):
        assert reverse(name) in body


@pytest.mark.parametrize("role", [RoleName.MEMBER, RoleName.RECEPTIONIST])
def test_other_roles_cannot_use_the_trainer_portal(client_for, role):
    client, _ = client_for(role)
    assert get(client, reverse("trainer_classes")).status_code == 403


def test_roster_hides_cancelled_bookings_and_old_classes(coach, athlete, make_user, make_sub,
                                                         today):  # fmt: skip
    client, me = coach
    sid = _class(me, today + 7 * D)
    _book(sid, athlete.pk)
    quitter = make_user(RoleName.MEMBER)
    make_sub(today - D, today + 60 * D, quitter)
    insert("class_bookings", schedule_id=sid, member_id=quitter.pk, booking_status="Cancelled")
    body = get(client, reverse("trainer_class", args=[sid])).content.decode()
    assert athlete.last_name in body and quitter.last_name not in body
    _class(me, today - 15 * D, "Ancient Spin")
    _class(me, today - 14 * D, "Recent Spin")
    listing = get(client, reverse("trainer_classes")).content.decode()
    assert "Recent Spin" in listing and "Ancient Spin" not in listing


def test_pt_count_comes_from_todays_active_subscription(coach, make_user, make_sub, today):
    client, me = coach
    person = make_user(RoleName.MEMBER)
    make_sub(today - 90 * D, today - 31 * D, person, status="Expired", remaining_pt_sessions=9)
    _program(me.pk, person.pk)
    body = get(client, reverse("trainer_members")).content.decode()
    assert "no active membership" in body and ">9<" not in body.replace(" ", "")


def test_clone_refuses_a_non_member_email(coach, make_user, today):
    client, me = coach
    template = _program(me.pk, None)
    insert("program_exercises", program_id=template, exercise_id=_exercise(), day_of_week=1,
           order_index=1, target_sets=5, target_reps=5)  # fmt: skip
    other_coach = make_user(RoleName.TRAINER)
    response = post(client, reverse("trainer_programs"), {
        "template": template, "member_email": other_coach.email, "start_date": today.isoformat(),
    })  # fmt: skip
    assert "No active member" in response.content.decode()
