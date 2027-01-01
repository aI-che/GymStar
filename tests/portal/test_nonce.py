"""S1 (docs/04 K40 (8)): a one-time form nonce is consumed atomically. Two requests that
loaded the same session before either saved it (a fast double click) must not both pass."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.portal.forms import consume_nonce, issue_nonce
from tests.memberships._concurrency import run_queued

KEY = "desk_money:1"


def _request(session_key: str | None = None) -> Any:
    """What consume_nonce reads from a request: its session."""
    return SimpleNamespace(session=SessionStore(session_key))


def _saved_nonce() -> tuple[str, str]:
    first = _request()
    value = issue_nonce(first, KEY)
    first.session.save()
    assert first.session.session_key is not None
    return first.session.session_key, value


@pytest.mark.django_db(databases=["default", "audit_log"])
def test_two_preloaded_requests_accept_a_nonce_once():
    key, value = _saved_nonce()
    a, b = _request(key), _request(key)
    _ = dict(a.session.items()), dict(b.session.items())  # both loaded before either saved
    assert consume_nonce(a, KEY, value) is True
    a.session.save()
    assert consume_nonce(b, KEY, value) is False


@pytest.mark.django_db(databases=["default", "audit_log"])
def test_consumed_even_when_the_request_never_saves_its_session():
    """The removal is written at once, not by the session middleware at the end."""
    key, value = _saved_nonce()
    a = _request(key)
    assert consume_nonce(a, KEY, value) is True  # a.session is never saved
    assert consume_nonce(_request(key), KEY, value) is False


@pytest.mark.django_db(databases=["default", "audit_log"])
@pytest.mark.parametrize("posted", [None, "", "wrong"])
def test_a_wrong_or_missing_value_fails_and_burns_the_nonce(posted):
    key, value = _saved_nonce()
    assert consume_nonce(_request(key), KEY, posted) is False
    assert consume_nonce(_request(key), KEY, value) is False


@pytest.mark.django_db(databases=["default", "audit_log"])
def test_no_session_row_is_false():
    assert consume_nonce(_request(), KEY, "anything") is False


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_parallel_pt_sales_with_one_nonce_take_one_payment(client_for, make_sub, today):
    from datetime import timedelta

    clerk_client, _ = client_for(RoleName.RECEPTIONIST)
    member = make_sub(today - timedelta(days=1), today + timedelta(days=30)).member
    page = clerk_client.get(reverse("staff_member", args=[member.pk])).content.decode()
    marker = 'name="form_nonce" value="'
    pt_form = page.index(f'action="{reverse("staff_pt_package", args=[member.pk])}"')
    start = page.index(marker, pt_form) + len(marker)  # g3: the PT form's own nonce
    nonce = page[start : page.index('"', start)]
    session_key = clerk_client.session.session_key
    data = {"sessions": 3, "amount": "300", "payment_method": "Cash", "form_nonce": nonce}

    def sell():
        twin = Client()
        twin.cookies = clerk_client.cookies
        response = cast(
            HttpResponse, twin.post(reverse("staff_pt_package", args=[member.pk]), data)
        )
        return response.status_code

    results = run_queued(
        "SELECT 1 FROM django_session WHERE session_key = %s FOR UPDATE", [session_key],
        [sell, sell], "%django_session%FOR UPDATE%",
    )  # fmt: skip
    assert results == [302, 302]
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM payments_and_pos WHERE member_id = %s", [member.pk])
        assert cur.fetchone() == (1,)
        cur.execute("SELECT remaining_pt_sessions FROM member_subscriptions"
                    " WHERE member_id = %s", [member.pk])  # fmt: skip
        assert cur.fetchone() == (3,)


@pytest.mark.django_db(databases=["default", "audit_log"])
def test_an_expired_session_has_no_nonce():
    key, value = _saved_nonce()
    with connection.cursor() as cur:
        cur.execute("UPDATE django_session SET expire_date = now() - interval '1 minute'"
                    " WHERE session_key = %s", [key])  # fmt: skip
    assert consume_nonce(_request(key), KEY, value) is False
