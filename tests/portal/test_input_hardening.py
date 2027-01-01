"""Checkbox state and validation of trainer feedback and desk searches."""

import re
from decimal import Decimal

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import RoleName
from tests.portal.conftest import get, post
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

FEEDBACK_MAX = 2000
SEARCH_MAX = 100


def _checkbox(body: str, name: str) -> str:
    match = re.search(rf'<input[^>]*name="{name}"[^>]*>', body)
    assert match, f"no input named {name}"
    tag = match.group(0)
    assert 'type="checkbox"' in tag
    return tag


def _browser_post(tag: str, name: str) -> dict[str, str]:
    """What a browser submits for this checkbox as rendered (unchanged by the user)."""
    if " checked" not in tag:
        return {}
    value = re.search(r'value="([^"]*)"', tag)
    return {name: value.group(1) if value else "on"}


def _one(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, list(params))
        return cur.fetchone()


# checkboxes


@pytest.mark.parametrize("active", [True, False])
def test_plan_checkbox_shows_the_stored_state(client_for, make_plan, active):
    client, _ = client_for(RoleName.OWNER)
    plan = make_plan(is_active=active)
    tag = _checkbox(get(client, reverse("staff_plan", args=[plan.pk])).content.decode(),
                    "is_active")  # fmt: skip
    assert (" checked" in tag) is active
    assert 'value="False"' not in tag and 'value="True"' not in tag


@pytest.mark.parametrize("active", [True, False])
def test_saving_a_plan_unchanged_keeps_is_active(client_for, make_plan, active):
    """Round trip as a browser does it: render, submit what is shown, compare."""
    client, _ = client_for(RoleName.OWNER)
    plan = make_plan(is_active=active, price="80.00")
    url = reverse("staff_plan", args=[plan.pk])
    tag = _checkbox(get(client, url).content.decode(), "is_active")
    data = {"plan_name": plan.plan_name, "duration_days": plan.duration_days, "price": "85.00",
            "max_classes_per_week": "", "includes_pt_sessions": 0}  # fmt: skip
    assert post(client, url, data | _browser_post(tag, "is_active")).status_code == 302
    assert _one("SELECT is_active, price FROM membership_plans WHERE plan_id = %s",
                [plan.pk]) == (active, Decimal("85.00"))  # fmt: skip


def test_announcement_checkbox_survives_a_refused_post(client_for):
    client, _ = client_for(RoleName.MANAGER)
    url = reverse("staff_announcements")
    assert " checked" not in _checkbox(get(client, url).content.decode(), "is_pinned")
    response = post(client, url, {"title": "Old", "body_text": "x", "priority_level": "Normal",
                                  "expires_at": "2000-01-01T10:00", "is_pinned": "on"})  # fmt: skip
    assert response.status_code == 200 and "in the past" in response.content.decode()
    assert " checked" in _checkbox(response.content.decode(), "is_pinned")


def test_a_pinned_announcement_is_saved_pinned(client_for):
    client, _ = client_for(RoleName.MANAGER)
    url = reverse("staff_announcements")
    tag = _checkbox(get(client, url).content.decode(), "is_pinned")
    value = re.search(r'value="([^"]*)"', tag)
    ticked = {"is_pinned": value.group(1) if value else "on"}  # ticked by the user
    post(client, url, {"title": "Pinned", "body_text": "x", "priority_level": "High"} | ticked)
    assert _one("SELECT is_pinned FROM announcements WHERE title = 'Pinned'") == (True,)


# feedback


@pytest.fixture
def feedback_case(client_for, make_user, make_sub, today):
    from datetime import timedelta

    client, coach = client_for(RoleName.TRAINER)
    member = make_user(RoleName.MEMBER)
    make_sub(today - timedelta(days=1), today + timedelta(days=30), member)
    program = insert("workout_programs", trainer_id=coach.pk, member_id=member.pk,
                     program_name="P", goal="Strength", is_template=False)  # fmt: skip
    exercise = insert("exercises", exercise_name="Hardening Squat", target_muscle_group="Legs")
    log = insert("member_workout_logs", member_id=member.pk, exercise_id=exercise,
                 sets_completed=1, reps_completed=1, weight_kg=Decimal("10"),
                 program_id=program)  # fmt: skip
    return client, log


def _feedback(log: int):
    return _one("SELECT trainer_feedback FROM member_workout_logs WHERE log_id = %s", [log])[0]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("Brace\x00 harder", "Null characters are not allowed"),
        ("x" * (FEEDBACK_MAX + 1), f"at most {FEEDBACK_MAX} characters"),
        ("   ", "Write some feedback"),
    ],  # fmt: skip
)
def test_bad_feedback_is_refused_with_a_message(feedback_case, text, fragment):
    client, log = feedback_case
    response = post(client, reverse("trainer_feedback", args=[log]), {"feedback": text},
                    follow=True)  # fmt: skip
    assert response.status_code == 200
    assert fragment in response.content.decode()
    assert _feedback(log) is None


def test_feedback_at_the_limit_is_saved(feedback_case):
    client, log = feedback_case
    post(client, reverse("trainer_feedback", args=[log]), {"feedback": "y" * FEEDBACK_MAX})
    assert _feedback(log) == "y" * FEEDBACK_MAX


# desk search


@pytest.mark.parametrize(
    ("q", "fragment"),
    [
        ("Ada\x00", "Null characters are not allowed"),
        ("a" * (SEARCH_MAX + 1), f"at most {SEARCH_MAX} characters"),
    ],  # fmt: skip
)
def test_bad_search_is_refused_with_a_message(client_for, make_user, q, fragment):
    client, _ = client_for(RoleName.RECEPTIONIST)
    someone = make_user(RoleName.MEMBER)
    response = get(client, reverse("staff_members"), data={"q": q})
    assert response.status_code == 200
    body = response.content.decode()
    assert fragment in body
    assert someone.email not in body  # no unfiltered list on a refused search


def test_search_at_the_limit_works(client_for, make_user):
    client, _ = client_for(RoleName.RECEPTIONIST)
    someone = make_user(RoleName.MEMBER)
    response = get(client, reverse("staff_members"), data={"q": someone.email.ljust(SEARCH_MAX)})
    assert response.status_code == 200
    assert someone.email in response.content.decode()  # surrounding spaces are stripped


def test_feedback_is_saved_as_cleaned(feedback_case):
    """The service gets the form's cleaned text, not the raw POST (surrounding spaces gone)."""
    client, log = feedback_case
    post(client, reverse("trainer_feedback", args=[log]), {"feedback": "  Sit deeper \n"})
    assert _feedback(log) == "Sit deeper"
