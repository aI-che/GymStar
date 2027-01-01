"""Missing classes return 404 for HTMX actions. Only a null weekly limit means unlimited."""

from datetime import timedelta

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
MISSING_CLASS = 999_999_999


@pytest.mark.parametrize("name", ["member_book", "member_cancel"])
def test_htmx_action_on_a_missing_class_is_404(client_for, name):
    client, _ = client_for(RoleName.MEMBER)
    response = post(client, reverse(name, args=[MISSING_CLASS]), HTTP_HX_REQUEST="true")
    assert response.status_code == 404


@pytest.mark.parametrize("name", ["member_book", "member_cancel"])
def test_plain_post_on_a_missing_class_still_explains(client_for, name):
    client, _ = client_for(RoleName.MEMBER)
    response = post(client, reverse(name, args=[MISSING_CLASS]), follow=True)
    assert response.status_code == 200
    body = response.content.decode()
    assert "No such class." in body or "no booked place" in body


@pytest.mark.parametrize(("limit", "shown"), [(0, "of 0<"), (3, "of 3<"), (None, "(no limit)<")])
def test_weekly_class_limit_shows_zero_as_zero(
    client_for, make_sub, make_plan, today, limit, shown
):
    client, member = client_for(RoleName.MEMBER)
    make_sub(today - timedelta(days=1), today + timedelta(days=20), member=member,
             plan=make_plan(max_classes_per_week=limit))  # fmt: skip
    body = get(client, reverse("member_home")).content.decode()
    row = body[body.index("Classes this week") :][:300]  # U7 member card (docs/15)
    assert shown in row
