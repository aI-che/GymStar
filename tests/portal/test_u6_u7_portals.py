"""U6/U7 (docs/15 §6): exercise picker (no full <select>, search, no-JS fallback), trainer
home timeline and member progress, member home card, workouts progress + body heat map."""

import json
from datetime import time, timedelta

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.core import bodymap
from apps.portal.exercise_picker import ExercisePickField, search
from apps.scheduling.bookings import book_class
from apps.scheduling.services import create_class
from apps.training.models import MemberWorkoutLog
from tests.portal.conftest import get, post
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)


def _ex(name, group="Chest", equipment="Barbell"):
    return insert("exercises", exercise_name=name, target_muscle_group=group,
                  equipment_required=equipment)  # fmt: skip


@pytest.fixture
def member(client_for, make_sub, make_plan, today):
    client, user = client_for(RoleName.MEMBER)
    make_sub(today - 3 * D, today + 20 * D, user, plan=make_plan(max_classes_per_week=2))
    return client, user


def _json_script(page: str, element_id: str):
    start = page.index(">", page.index(f'id="{element_id}"')) + 1
    return json.loads(page[start : page.index("</script>", start)])


# --- exercise picker -------------------------------------------------------------------------


def test_search_ranks_exact_and_prefix_first():
    _ex("Incline Bench Press")
    _ex("Bench Press")
    _ex("Bench Press Close Grip")
    assert [e.exercise_name for e in search("bench press")] == [
        "Bench Press", "Bench Press Close Grip", "Incline Bench Press"]  # fmt: skip
    assert list(search("")) == [] and list(search("\x00")) == []


def test_field_accepts_an_id_one_match_or_asks_to_choose():
    a, _ = _ex("Zercher Squat"), _ex("Zercher Squat Pause")
    field = ExercisePickField()
    assert field.clean({"id": str(a), "q": ""}).pk == a
    assert field.clean({"id": "", "q": "zercher squat"}).pk == a  # exact name wins
    assert field.clean(str(a)).pk == a  # a plain id, as the services' tests post it
    with pytest.raises(Exception, match="Choose one"):
        field.clean({"id": "", "q": "zercher"})
    with pytest.raises(Exception, match="No exercise"):
        field.clean({"id": "", "q": "nothing like this"})


def test_workouts_page_has_no_full_exercise_list(member):
    client, _ = member
    for n in range(30):
        _ex(f"Filler Lift {n}")
    page = get(client, reverse("member_workouts")).content.decode()
    assert "Filler Lift" not in page and 'name="exercise_q"' in page


def test_log_without_javascript_by_name(member):
    client, user = member
    lift = _ex("Hack Squat", group="Quadriceps")
    _ex("Hack Squat Machine")
    data = {"exercise_q": "hack squat", "sets_completed": 3, "reps_completed": 8,
            "weight_kg": "60"}  # fmt: skip
    assert post(client, reverse("member_workouts"), data).status_code == 302  # exact name
    two = post(client, reverse("member_workouts"), data | {"exercise_q": "hack"})
    page = two.content.decode()
    assert "Several exercises match" in page and f'value="{lift}"' in page  # choose below
    assert post(client, reverse("member_workouts"),
                data | {"exercise_q": "hack", "exercise": lift}).status_code == 302  # fmt: skip
    assert MemberWorkoutLog.objects.filter(member=user, exercise_id=lift).count() == 2


def test_suggest_endpoint(member):
    client, _ = member
    _ex("Cable Fly")
    url = reverse("exercise_suggest")
    part = get(client, url, data={"name": "slots-0-exercise", "slots-0-exercise_q": "cable"})
    body = part.content.decode()
    assert 'name="slots-0-exercise"' in body and "Cable Fly" in body and "<html" not in body
    odd = get(client, url, data={"name": '"><script>', "exercise_q": "cable"}).content.decode()
    assert "<script>" not in odd and 'name="exercise"' in odd


def test_program_builder_uses_the_picker(client_for):
    client, _ = client_for(RoleName.TRAINER)
    _ex("Builder Row")
    page = get(client, reverse("trainer_program_new")).content.decode()
    assert page.count('class="picker"') == 6 and "Builder Row" not in page


# --- trainer ----------------------------------------------------------------------------------


def test_trainer_home_timeline(client_for, make_user, today):
    client, coach = client_for(RoleName.TRAINER)
    room = insert("rooms_facilities", room_name="Timeline Room", max_capacity=20)
    later = create_class(coach.pk, room, "Late Spin", "Cardio", today + D, time(18), time(19), 8)
    page = get(client, reverse("trainer_home")).content.decode()
    assert "No classes today." in page and "Late Spin" in page
    assert reverse("trainer_class", args=[later]) in page
    assert "Quick links" not in page  # the timeline replaces the link cards


def test_trainer_member_page_progress_and_heat(client_for, make_user, make_sub, today):
    client, coach = client_for(RoleName.TRAINER)
    athlete = make_user()
    make_sub(today - 3 * D, today + 20 * D, athlete)
    lift = _ex("Front Squat", group="Quadriceps")
    insert("workout_programs", trainer_id=coach.pk, member_id=athlete.pk,
           program_name="Legs", goal="Strength", is_template=False)  # fmt: skip
    for n, kg in enumerate(("80", "85", "90")):
        insert("member_workout_logs", member_id=athlete.pk, exercise_id=lift, sets_completed=3,
               reps_completed=5, weight_kg=kg, performed_date=today - (10 - n) * D)  # fmt: skip
    page = get(client, reverse("trainer_member", args=[athlete.pk])).content.decode()
    series = _json_script(page, "progress-data")["series"]
    assert series == [{"exercise": "Front Squat", "points": [
        {"date": (today - (10 - n) * D).isoformat(), "kg": kg} for n, kg in
        enumerate((80.0, 85.0, 90.0))]}]  # fmt: skip
    assert "--bm-quadriceps:color-mix" in page and "Volume by muscle" in page


def test_heat_levels():
    levels = bodymap.heat({"Chest": 100, "Biceps": 10, "Glutes": 50, "Abductors": 90, "X": 5})
    assert levels["chest"] == 5 and levels["biceps"] == 1
    assert levels["gluteal"] == 5  # glutes and abductors share the drawing: the higher wins
    assert bodymap.heat({}) == {} and bodymap.heat({"Chest": 0}) == {}


# --- member -----------------------------------------------------------------------------------


def test_member_home_card(member, make_user, today):
    client, user = member
    coach = make_user(RoleName.TRAINER)
    room = insert("rooms_facilities", room_name="Card Room", max_capacity=20)
    day = today + D
    sid = create_class(coach.pk, room, "Card Yoga", "Yoga", day, time(9), time(10), 10)
    book_class(user.pk, sid)
    page = get(client, reverse("member_home")).content.decode()
    assert "Card Yoga" in page and "Days left" in page and "20" in page
    same_week = day.isocalendar()[1] == today.isocalendar()[1]
    used = '1 <span class="font-normal text-slate-500">of 2' if same_week else "0 <span"
    assert used in page


def test_member_without_membership_sees_buy(client_for):
    client, _ = client_for(RoleName.MEMBER)
    page = get(client, reverse("member_home")).content.decode()
    assert "No membership covers today" in page and "Buy a plan" in page


def test_workouts_page_has_chart_and_heat(member, today):
    client, user = member
    lift = _ex("Seated Row", group="Middle Back")
    insert("member_workout_logs", member_id=user.pk, exercise_id=lift, sets_completed=3,
           reps_completed=10, weight_kg="40", performed_date=today)  # fmt: skip
    page = get(client, reverse("member_workouts")).content.decode()
    assert _json_script(page, "progress-data")["series"][0]["exercise"] == "Seated Row"
    assert 'data-island="progress-chart"' in page and "--bm-upper-back:color-mix" in page
