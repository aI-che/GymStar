"""L3a admin portal — front desk (docs/04 K40 (6)): member search and detail, desk
registration (TXN-UC-01 with staff, Cash allowed), renewal (SP 1), PT package sale (R7),
freeze / early unfreeze (K11), check-in desk (TXN-UC-04, verified_by = the clerk)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.urls import reverse

from apps.accounts.models import RoleName, User
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)


@pytest.fixture
def desk(client_for):
    return client_for(RoleName.RECEPTIONIST)


@pytest.fixture
def person(make_user, make_sub, today):
    user = make_user(RoleName.MEMBER)
    make_sub(today - 5 * D, today + 25 * D, user)
    return user


def _nonce(client, url: str, form: str | None = None) -> str:
    """The first nonce on the page, or that of the form posting to `form` (g3: one per form)."""
    body = get(client, url).content.decode()
    marker = 'name="form_nonce" value="'
    at = 0 if form is None else body.index(f'action="{form}"')
    start = body.index(marker, at) + len(marker)
    return body[start : body.index('"', start)]


def _one(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, list(params))
        return cur.fetchall()


# --- members ----------------------------------------------------------------------------------


def test_member_search(desk, person, make_user):
    client, _ = desk
    other = make_user(RoleName.MEMBER)
    coach = make_user(RoleName.TRAINER)
    body = get(client, reverse("staff_members"), data={"q": person.last_name}).content.decode()
    assert person.email in body and other.email not in body
    everyone = get(client, reverse("staff_members")).content.decode()
    assert other.email in everyone and coach.email not in everyone  # members only


def test_member_detail_shows_subscriptions_and_payments(desk, person, make_plan):
    client, _ = desk
    body = get(client, reverse("staff_member", args=[person.pk])).content.decode()
    assert person.email in body and "Active" in body


def test_non_member_detail_is_404(desk, make_user):
    client, _ = desk
    coach = make_user(RoleName.TRAINER)
    assert get(client, reverse("staff_member", args=[coach.pk])).status_code == 404


def test_desk_registration_with_cash(desk, make_plan):
    client, clerk = desk
    plan = make_plan(price="250.00")
    url = reverse("staff_member_new")
    data = {"first_name": "Ada", "last_name": "Desk", "email": "ada.desk@example.com",
            "password1": "Unusual-Pass-42", "password2": "Unusual-Pass-42", "plan": plan.pk,
            "payment_method": "Cash", "form_nonce": _nonce(client, url)}  # fmt: skip
    response = post(client, url, data)
    user = User.objects.get(email="ada.desk@example.com")
    assert response.status_code == 302 and response["Location"].endswith(f"/{user.pk}/")
    paid = _one("SELECT payment_method, staff_id, amount FROM payments_and_pos"
                " WHERE member_id = %s", [user.pk])  # fmt: skip
    assert paid == [("Cash", clerk.pk, Decimal("250.00"))]
    again = post(client, url, data, follow=True)  # same nonce: no second period
    assert "already submitted" in again.content.decode()
    assert _one("SELECT count(*) FROM member_subscriptions WHERE member_id = %s",
                [user.pk]) == [(1,)]  # fmt: skip


def test_renew_at_the_desk(desk, person, make_plan):
    client, clerk = desk
    plan = make_plan(price="99.00")
    url = reverse("staff_member", args=[person.pk])
    response = post(client, reverse("staff_renew", args=[person.pk]),
                    {"plan": plan.pk, "payment_method": "Cash",
                     "form_nonce": _nonce(client, url)}, follow=True)  # fmt: skip
    assert "Renewed" in response.content.decode()
    assert _one("SELECT count(*) FROM member_subscriptions WHERE member_id = %s",
                [person.pk]) == [(2,)]  # fmt: skip


def test_sell_pt_package(desk, person):
    client, clerk = desk
    url, pt = (
        reverse("staff_member", args=[person.pk]),
        reverse("staff_pt_package", args=[person.pk]),
    )
    response = post(client, pt,
                    {"sessions": 10, "amount": "1500.00", "payment_method": "Credit_Card",
                     "form_nonce": _nonce(client, url, pt)}, follow=True)  # fmt: skip
    assert "10 PT sessions added" in response.content.decode()
    assert _one("SELECT remaining_pt_sessions FROM member_subscriptions WHERE member_id = %s",
                [person.pk]) == [(10,)]  # fmt: skip
    assert _one("SELECT transaction_type, staff_id FROM payments_and_pos"
                " WHERE member_id = %s", [person.pk]) == [("PT_Package", clerk.pk)]  # fmt: skip


def test_pt_package_refusal_is_explained(desk, make_user):
    client, _ = desk
    lapsed = make_user(RoleName.MEMBER)
    url, pt = (
        reverse("staff_member", args=[lapsed.pk]),
        reverse("staff_pt_package", args=[lapsed.pk]),
    )
    response = post(client, pt,
                    {"sessions": 5, "amount": "500", "payment_method": "Cash",
                     "form_nonce": _nonce(client, url, pt)}, follow=True)  # fmt: skip
    assert "active on the class day" not in response.content.decode()
    assert "membership that is active" in response.content.decode()


def test_freeze_and_unfreeze_at_the_desk(desk, person):
    client, _ = desk
    sub = _one("SELECT subscription_id FROM member_subscriptions WHERE member_id = %s",
               [person.pk])[0][0]  # fmt: skip
    post(client, reverse("staff_freeze", args=[sub]), {"days": 10})
    assert _one("SELECT status FROM member_subscriptions WHERE subscription_id = %s",
                [sub]) == [("Frozen",)]  # fmt: skip
    post(client, reverse("staff_unfreeze", args=[sub]))
    assert _one("SELECT status FROM member_subscriptions WHERE subscription_id = %s",
                [sub]) == [("Active",)]  # fmt: skip


# --- check-in desk ----------------------------------------------------------------------------


def test_desk_check_in_records_the_clerk(desk, person):
    client, clerk = desk
    response = post(client, reverse("staff_checkin"), {"member_email": person.email.upper()},
                    follow=True)  # fmt: skip
    assert "Approved" in response.content.decode()
    assert _one("SELECT access_method, verified_by_id, checkin_status FROM attendance_checkins"
                " WHERE member_id = %s", [person.pk]) == [
        ("Reception_Desk", clerk.pk, "Approved")]  # fmt: skip


def test_rejected_check_in_is_shown(desk, make_user):
    client, _ = desk
    lapsed = make_user(RoleName.MEMBER)
    response = post(client, reverse("staff_checkin"), {"member_email": lapsed.email},
                    follow=True)  # fmt: skip
    assert "No membership" in response.content.decode()
    assert _one("SELECT checkin_status FROM attendance_checkins WHERE member_id = %s",
                [lapsed.pk]) == [("Rejected_No_Sub",)]  # fmt: skip


def test_check_in_unknown_email(desk):
    client, _ = desk
    response = post(client, reverse("staff_checkin"), {"member_email": "ghost@example.com"})
    assert "No active member" in response.content.decode()
    assert _one("SELECT count(*) FROM attendance_checkins") == [(0,)]


# --- access -----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.MEMBER])
@pytest.mark.parametrize("name", ["staff_members", "staff_checkin", "staff_member_new"])
def test_desk_pages_are_staff_only(client_for, role, name):
    client, _ = client_for(role)
    assert get(client, reverse(name)).status_code == 403


def test_staff_menu_has_the_desk_pages(desk):
    client, _ = desk
    body = get(client, reverse("staff_home")).content.decode()
    for name in ("staff_members", "staff_checkin"):
        assert reverse(name) in body


def test_a_repeated_money_form_takes_one_payment(desk, person):
    client, _ = desk
    data = {"sessions": 2, "amount": "200", "payment_method": "Cash",
            "form_nonce": _nonce(client, reverse("staff_member", args=[person.pk]),
                                 reverse("staff_pt_package", args=[person.pk]))}  # fmt: skip
    post(client, reverse("staff_pt_package", args=[person.pk]), data)
    again = post(client, reverse("staff_pt_package", args=[person.pk]), data, follow=True)
    assert "already submitted" in again.content.decode()
    assert _one("SELECT count(*) FROM payments_and_pos WHERE member_id = %s",
                [person.pk]) == [(1,)]  # fmt: skip


def test_member_detail_shows_todays_real_state(desk, make_user, make_sub, today):
    """K11 lazy path: a period that ended yesterday is shown (and stored) as Expired."""
    client, _ = desk
    lapsed = make_user(RoleName.MEMBER)
    make_sub(today - 40 * D, today - D, lapsed)
    get(client, reverse("staff_member", args=[lapsed.pk]))
    assert _one("SELECT status FROM member_subscriptions WHERE member_id = %s",
                [lapsed.pk]) == [("Expired",)]  # fmt: skip
