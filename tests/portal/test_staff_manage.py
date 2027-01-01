"""L3b admin portal — management (docs/04 K40 (7)): plans (Owner-only writes), rooms, classes
(create / weekly series / cancel, DB refusals as codes), exercise catalog (23503 → in use),
announcements, revenue (View 1 + @ant-design/plots island)."""

import itertools
from datetime import time, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import RoleName
from tests.portal.conftest import get, post
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)
_seq = itertools.count(1)


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, list(params))
        return cur.fetchall()


@pytest.fixture
def owner(client_for):
    return client_for(RoleName.OWNER)


@pytest.fixture
def manager(client_for):
    return client_for(RoleName.MANAGER)


def _room(capacity=20, name=None) -> int:
    return insert("rooms_facilities", room_name=name or f"MRoom {next(_seq)}",
                  max_capacity=capacity)  # fmt: skip


# --- plans ------------------------------------------------------------------------------------


def _plan_data(**changes):
    base = {"plan_name": "Gold", "duration_days": 30, "price": "300.00",
            "max_classes_per_week": "", "includes_pt_sessions": 0, "is_active": "on"}  # fmt: skip
    return base | changes


def test_owner_creates_and_reprices_a_plan(owner):
    client, _ = owner
    assert post(client, reverse("staff_plan_new"), _plan_data()).status_code == 302
    ((plan_id, price),) = _rows(
        "SELECT plan_id, price FROM membership_plans WHERE plan_name = 'Gold'"
    )
    assert price == Decimal("300.00")
    post(client, reverse("staff_plan", args=[plan_id]), _plan_data(price="350.00"))
    assert _rows("SELECT price FROM membership_plans WHERE plan_id = %s", [plan_id]) == [
        (Decimal("350.00"),)]  # fmt: skip


def test_manager_sees_plans_but_cannot_change_them(manager):
    client, _ = manager
    assert get(client, reverse("staff_plans")).status_code == 200
    assert get(client, reverse("staff_plan_new")).status_code == 403


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"duration_days": 0}, "greater than or equal to 1"),
        ({"duration_days": 4000}, "less than or equal to 3660"),
        ({"price": "0"}, "greater than or equal to 0.01"),
    ],  # fmt: skip
)
def test_plan_form_limits(owner, changes, fragment):
    client, _ = owner
    response = post(client, reverse("staff_plan_new"), _plan_data(**changes))
    assert response.status_code == 200 and fragment in response.content.decode()


# --- rooms ------------------------------------------------------------------------------------


def test_manager_creates_a_room(manager):
    client, _ = manager
    post(client, reverse("staff_room_new"), {"room_name": "Studio A", "max_capacity": 25,
                                             "status": "Open"})  # fmt: skip
    assert _rows("SELECT max_capacity FROM rooms_facilities WHERE room_name = 'Studio A'") == [
        (25,)]  # fmt: skip


def test_room_capacity_below_a_class_is_explained(manager, make_user, today):
    client, _ = manager
    room = _room(20)
    insert("class_schedules", trainer_id=make_user(RoleName.TRAINER).pk, room_id=room,
           class_title="Big", category="Cardio", max_participants=15,
           schedule_date=today + 3 * D, start_time=time(10), end_time=time(11))  # fmt: skip
    response = post(client, reverse("staff_room", args=[room]),
                    {"room_name": "Kept", "max_capacity": 10, "status": "Open"})  # fmt: skip
    assert response.status_code == 200
    assert "smaller than an upcoming class" in response.content.decode()
    assert _rows("SELECT max_capacity FROM rooms_facilities WHERE room_id = %s", [room]) == [
        (20,)]  # fmt: skip


def test_closing_a_room_warns_about_upcoming_classes(manager, make_user, today):
    client, _ = manager
    room = _room(20)
    insert("class_schedules", trainer_id=make_user(RoleName.TRAINER).pk, room_id=room,
           class_title="Doomed Spin", category="Cardio", max_participants=5,
           schedule_date=today + 3 * D, start_time=time(10), end_time=time(11))  # fmt: skip
    response = post(client, reverse("staff_room", args=[room]),
                    {"room_name": "Closing", "max_capacity": 20, "status": "Closed"},
                    follow=True)  # fmt: skip
    body = response.content.decode()
    assert "Doomed Spin" in body and "still has 1 upcoming class" in body


def test_receptionist_cannot_create_rooms(client_for):
    client, _ = client_for(RoleName.RECEPTIONIST)
    assert get(client, reverse("staff_room_new")).status_code == 403
    assert get(client, reverse("staff_rooms")).status_code == 200


# --- classes ----------------------------------------------------------------------------------


def _class_data(trainer, room, day, **changes):
    return {"trainer": trainer.pk, "room": room, "class_title": "HIIT", "category": "Cardio",
            "schedule_date": day.isoformat(), "start_time": "18:00", "end_time": "19:00",
            "max_participants": 12, "weeks": 1} | changes  # fmt: skip


def test_create_a_class_and_a_series(manager, make_user, today):
    client, _ = manager
    coach, room = make_user(RoleName.TRAINER), _room()
    post(client, reverse("staff_class_new"), _class_data(coach, room, today + 2 * D))
    post(client, reverse("staff_class_new"),
         _class_data(coach, room, today + 3 * D, class_title="Weekly Yoga", weeks=4))  # fmt: skip
    assert _rows("SELECT class_title, count(*) FROM class_schedules GROUP BY class_title"
                 " ORDER BY class_title") == [("HIIT", 1), ("Weekly Yoga", 4)]  # fmt: skip


@pytest.mark.parametrize(
    ("clash", "fragment"),
    [("room", "room is taken"), ("trainer", "trainer"), ("capacity", "does not fit")],
)
def test_class_refusals_are_explained(manager, make_user, today, clash, fragment):
    client, _ = manager
    coach, room = make_user(RoleName.TRAINER), _room(10)
    day = today + 2 * D
    if clash != "capacity":
        post(client, reverse("staff_class_new"), _class_data(coach, room, day, max_participants=5))
    other = _class_data(make_user(RoleName.TRAINER), room, day, max_participants=5) if (
        clash == "room") else (
        _class_data(coach, _room(), day) if clash == "trainer" else
        _class_data(coach, room, day, max_participants=50))  # fmt: skip
    response = post(client, reverse("staff_class_new"), other)
    assert response.status_code == 200
    assert fragment in response.content.decode().lower()


def test_cancel_a_class(manager, make_user, today):
    client, _ = manager
    coach, room = make_user(RoleName.TRAINER), _room()
    post(client, reverse("staff_class_new"), _class_data(coach, room, today + 2 * D))
    ((sid,),) = _rows("SELECT schedule_id FROM class_schedules")
    response = post(client, reverse("staff_class_cancel", args=[sid]), follow=True)
    assert "Class cancelled" in response.content.decode()
    assert _rows("SELECT status FROM class_schedules") == [("Cancelled",)]


def test_cancel_a_series(manager, make_user, today):
    client, _ = manager
    coach, room = make_user(RoleName.TRAINER), _room()
    post(client, reverse("staff_class_new"), _class_data(coach, room, today + 2 * D, weeks=3))
    first = _rows("SELECT min(schedule_id) FROM class_schedules")[0][0]
    post(client, reverse("staff_class_cancel", args=[first]), {"series": "1"})
    assert _rows("SELECT DISTINCT status FROM class_schedules") == [("Cancelled",)]


# --- exercises --------------------------------------------------------------------------------


def test_exercise_catalog_create_and_delete(manager):
    client, _ = manager
    post(client, reverse("staff_exercise_new"), {"exercise_name": "Deadlift",
                                                 "target_muscle_group": "Back"})  # fmt: skip
    ((ex,),) = _rows("SELECT exercise_id FROM exercises WHERE exercise_name = 'Deadlift'")
    response = post(client, reverse("staff_exercise_delete", args=[ex]), follow=True)
    assert "Exercise deleted" in response.content.decode()
    assert _rows("SELECT count(*) FROM exercises") == [(0,)]


def test_deleting_a_used_exercise_is_explained(manager, make_user):
    client, _ = manager
    ex = insert("exercises", exercise_name="Row", target_muscle_group="Back")
    member = make_user(RoleName.MEMBER)
    insert("member_workout_logs", member_id=member.pk, exercise_id=ex, sets_completed=1,
           reps_completed=1, weight_kg=Decimal("10"))  # fmt: skip
    response = post(client, reverse("staff_exercise_delete", args=[ex]), follow=True)
    assert "in use" in response.content.decode()
    assert _rows("SELECT count(*) FROM exercises") == [(1,)]


def test_duplicate_exercise_name_is_a_form_error(manager):
    client, _ = manager
    insert("exercises", exercise_name="Lunge", target_muscle_group="Legs")
    data = {"exercise_name": "Lunge", "target_muscle_group": "Legs"}
    response = post(client, reverse("staff_exercise_new"), data)
    assert response.status_code == 200 and "already exists" in response.content.decode()


# --- announcements ----------------------------------------------------------------------------


def test_manager_publishes_and_deletes_an_announcement(manager):
    client, me = manager
    data = {"title": "Pool closed", "body_text": "Sorry", "priority_level": "High",
            "target_role": ""}  # fmt: skip
    post(client, reverse("staff_announcements"), data)
    assert _rows("SELECT author_id, priority_level, target_role_id FROM announcements") == [
        (me.pk, "High", None)]  # fmt: skip
    ((aid,),) = _rows("SELECT announcement_id FROM announcements")
    post(client, reverse("staff_announcement_delete", args=[aid]))
    assert _rows("SELECT count(*) FROM announcements") == [(0,)]


def test_announcement_refusal_is_explained(manager):
    client, _ = manager
    response = post(client, reverse("staff_announcements"), {
        "title": "Old news", "body_text": "x", "priority_level": "Normal",
        "expires_at": "2000-01-01T10:00"})  # fmt: skip
    assert response.status_code == 200 and "in the past" in response.content.decode()


def test_receptionist_cannot_publish(client_for):
    client, _ = client_for(RoleName.RECEPTIONIST)
    assert get(client, reverse("staff_announcements")).status_code == 403


# --- revenue ----------------------------------------------------------------------------------


def test_revenue_page_has_the_chart_data(manager, make_plan, make_user, today):
    from apps.memberships.enrollment import enroll_or_renew_member

    client, me = manager
    member = make_user(RoleName.MEMBER)
    enroll_or_renew_member(member.pk, make_plan(price="120.00").pk, "Cash", me.pk)
    body = get(client, reverse("staff_revenue")).content.decode()
    assert 'id="revenue-data"' in body and "120.00" in body
    assert 'data-island="revenue-board"' in body and "chart-4.6.1" not in body


@pytest.mark.parametrize("role", [RoleName.RECEPTIONIST, RoleName.TRAINER])
def test_revenue_is_owner_and_manager_only(client_for, role):
    client, _ = client_for(role)
    assert get(client, reverse("staff_revenue")).status_code == 403


def test_owner_menu_has_every_admin_page(owner):
    client, _ = owner
    body = get(client, reverse("staff_home")).content.decode()
    for name in ("staff_plans", "staff_rooms", "staff_classes", "staff_exercises",
                 "staff_announcements", "staff_revenue", "audit_query_logs"):  # fmt: skip
        assert reverse(name) in body


def test_receptionist_menu_hides_manager_pages(client_for):
    client, _ = client_for(RoleName.RECEPTIONIST)
    body = get(client, reverse("staff_home")).content.decode()
    assert reverse("staff_revenue") not in body and reverse("staff_announcements") not in body


def test_class_form_offers_only_open_rooms_and_active_trainers(manager, make_user):
    client, _ = manager
    _room(name="Open Hall")
    closed = _room(name="Shut Hall")
    with connection.cursor() as cur:
        cur.execute("UPDATE rooms_facilities SET status = 'Closed' WHERE room_id = %s", [closed])
    active, gone = make_user(RoleName.TRAINER), make_user(RoleName.TRAINER)
    gone.is_active = False
    gone.save()
    body = get(client, reverse("staff_class_new")).content.decode()
    assert "Open Hall" in body and "Shut Hall" not in body
    assert active.last_name in body and gone.last_name not in body
