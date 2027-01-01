"""Shared form template (templates/portal/_form_fields.html)."""

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.training.models import Exercise
from tests.portal.conftest import get

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])


def test_long_text_is_a_textarea_that_keeps_line_breaks(client_for):
    """2026-12-21: TextFields rendered as <input type="">, which drops line breaks on save."""
    ex = Exercise.objects.create(exercise_name="Wrist Roller", target_muscle_group="Forearms",
                                 instructions="1. Hold the bar.\n2. Roll it up.")  # fmt: skip
    client, _ = client_for(RoleName.OWNER)
    body = get(client, reverse("staff_exercise_edit", args=[ex.pk])).content.decode()
    assert '<textarea class="field" rows="6" name="instructions"' in body
    assert ">1. Hold the bar.\n2. Roll it up.</textarea>" in body
    assert 'type=""' not in body
