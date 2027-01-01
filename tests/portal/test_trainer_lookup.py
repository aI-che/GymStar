"""R-3 (final security review, docs/07 §9): a trainer finds a member by e-mail only when the
member has a current membership (Active or Frozen today), every refusal reads the same, and
20 failed lookups per trainer within 15 minutes stop further lookups (no bulk enumeration).
Assigning a program still starts the trainer-member relationship (docs/09)."""

from datetime import timedelta

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.training.models import WorkoutProgram
from tests.portal.conftest import post
from tests.portal.test_trainer_portal import _exercise, _program
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
D = timedelta(days=1)
REFUSED = "No active member has that email."
LOCKED = "Too many failed member lookups"


@pytest.fixture
def coach(client_for):
    return client_for(RoleName.TRAINER)


def _template(trainer_id: int) -> int:
    template = _program(trainer_id, None, "Base")
    insert("program_exercises", program_id=template, exercise_id=_exercise(), day_of_week=1,
           order_index=1, target_sets=3, target_reps=10)  # fmt: skip
    return template


def _clone(client, template: int, email: str, today):
    return post(client, reverse("trainer_programs"), {
        "template": template, "member_email": email, "start_date": today.isoformat(),
    })  # fmt: skip


def _programs_of(member) -> int:
    return WorkoutProgram.objects.filter(member=member).count()


def test_a_current_member_is_found(coach, make_user, make_sub, today):
    client, me = coach
    member = make_user(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 20 * D, member)
    assert _clone(client, _template(me.pk), member.email, today).status_code == 302
    assert _programs_of(member) == 1


def test_a_frozen_member_is_found(coach, make_user, make_sub, today):
    client, me = coach
    member, desk = make_user(RoleName.MEMBER), make_user(RoleName.RECEPTIONIST)
    make_sub(today - 5 * D, today + 30 * D, member, status="Frozen",
             freeze_start_date=today - D, freeze_planned_end_date=today + 9 * D,
             freeze_end_date=today + 9 * D, frozen_by=desk)  # fmt: skip
    assert _clone(client, _template(me.pk), member.email, today).status_code == 302


@pytest.mark.parametrize("case", ["expired", "future", "none", "unknown", "trainer"])
def test_everyone_else_gets_the_same_refusal(coach, make_user, make_sub, today, case):
    client, me = coach
    member = make_user(RoleName.TRAINER if case == "trainer" else RoleName.MEMBER)
    if case == "expired":
        make_sub(today - 60 * D, today - 30 * D, member, status="Expired")
    if case == "future":
        make_sub(today + 2 * D, today + 30 * D, member, status="Pending")
    email = "ghost@example.com" if case == "unknown" else member.email
    response = _clone(client, _template(me.pk), email, today)
    assert response.status_code == 200 and REFUSED in response.content.decode()
    assert _programs_of(member) == 0


def test_the_new_program_form_uses_the_same_rule(coach, make_user, make_sub, today):
    client, _me = coach
    lapsed = make_user(RoleName.MEMBER)
    make_sub(today - 60 * D, today - 30 * D, lapsed, status="Expired")
    response = post(client, reverse("trainer_program_new"), {
        "program_name": "Push", "goal": "Strength", "member_email": lapsed.email,
        "slots-TOTAL_FORMS": "1", "slots-INITIAL_FORMS": "0",
        "slots-0-exercise": _exercise(), "slots-0-day_of_week": "1",
        "slots-0-order_index": "1", "slots-0-target_sets": "3", "slots-0-target_reps": "8",
    })  # fmt: skip
    assert REFUSED in response.content.decode() and _programs_of(lapsed) == 0


def test_twenty_failed_lookups_stop_further_lookups(coach, client_for, make_user, make_sub,
                                                    today):  # fmt: skip
    client, me = coach
    template = _template(me.pk)
    member = make_user(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 20 * D, member)
    for n in range(20):
        _clone(client, template, f"probe{n}@example.com", today)
    response = _clone(client, template, member.email, today)
    assert LOCKED in response.content.decode() and _programs_of(member) == 0
    other, them = client_for(RoleName.TRAINER)  # the cap is per trainer
    assert _clone(other, _template(them.pk), member.email, today).status_code == 302


def test_successful_lookups_do_not_count(coach, make_user, make_sub, today):
    client, me = coach
    template = _template(me.pk)
    member = make_user(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 20 * D, member)
    for _ in range(25):
        assert _clone(client, template, member.email, today).status_code == 302
