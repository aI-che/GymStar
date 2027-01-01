"""R-2 (final security review, docs/07 §9): password reset by e-mail.

Django's stateless token flow (no new table). The request page answers the same whether or
not the account exists; a link works once and expires after PASSWORD_RESET_TIMEOUT; requests
are capped per e-mail and per client address; the whole flow is off until e-mail delivery is
configured (DJANGO_PASSWORD_RESET_ENABLED)."""

import importlib
import re
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from django.contrib.auth import get_user
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.http import HttpResponse
from django.test import Client, override_settings
from django.urls import reverse

from tests.portal.conftest import post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
NEW = "Fresh-pass-2026!"  # noqa: S105 - test value
OLD = "pw-12345"  # make_user's password  # noqa: S105
LINK = re.compile(r"https?://[^/\s]+(/accounts/reset/[^/\s]+/[^/\s]+/)")
EXPIRED = "no longer valid"


def _outbox() -> list[Any]:
    return mail.outbox  # type: ignore[attr-defined]  # set by the locmem test backend


def _get(client: Client, url: str, **kw: Any) -> HttpResponse:
    return cast(HttpResponse, client.get(url, **kw))


def _ask(email: str, ip: str = "10.0.0.1"):
    return post(Client(), reverse("password_reset"), {"email": email}, REMOTE_ADDR=ip)


def _link() -> str:
    match = LINK.search(_outbox()[-1].body)
    assert match, _outbox()[-1].body
    return match.group(1)


def _open(link: str):
    return _get(Client(), link, follow=True)


def _set_password(link: str, password: str = NEW):
    client = Client()
    page = _get(client, link, follow=True)  # Django moves the token into the session, redirects
    chain = getattr(page, "redirect_chain", [])
    url = chain[-1][0] if chain else link
    return post(client, url, {"new_password1": password, "new_password2": password})


def _can_sign_in(email: str, password: str) -> bool:
    client = Client()
    post(client, reverse("login"), {"username": email, "password": password},
         REMOTE_ADDR="10.5.5.5")  # fmt: skip
    return get_user(client).is_authenticated  # type: ignore[arg-type]


def test_a_known_account_gets_one_link(make_user):
    user = make_user()
    response = _ask(user.email)
    assert response.status_code == 302 and response["Location"] == reverse("password_reset_done")
    assert len(_outbox()) == 1 and _outbox()[0].to == [user.email]
    assert OLD not in _outbox()[0].body and _link()


def test_unknown_and_inactive_accounts_get_the_same_answer_and_no_mail(make_user):
    inactive = make_user(is_active=False)
    for email in ("ghost@example.com", inactive.email):
        assert _ask(email)["Location"] == reverse("password_reset_done")
    assert _outbox() == []


def test_the_link_sets_a_new_password_once(make_user):
    user = make_user()
    _ask(user.email)
    link = _link()
    done = _set_password(link)
    assert done.status_code == 302 and done["Location"] == reverse("password_reset_complete")
    assert _can_sign_in(user.email, NEW) and not _can_sign_in(user.email, OLD)
    assert EXPIRED in _open(link).content.decode()


def test_the_link_expires_after_an_hour(make_user, monkeypatch):
    user = make_user()
    _ask(user.email)
    link = _link()
    later = datetime.now() + timedelta(seconds=3601)
    monkeypatch.setattr(PasswordResetTokenGenerator, "_now", lambda self: later)
    assert EXPIRED in _open(link).content.decode()
    assert _can_sign_in(user.email, OLD)


def test_the_new_password_must_pass_the_validators(make_user):
    user = make_user()
    _ask(user.email)
    response = _set_password(_link(), "123")
    assert response.status_code == 200 and _can_sign_in(user.email, OLD)


def test_three_requests_per_email_then_silence(make_user):
    user = make_user()
    for n in range(5):  # a new address each time does not help
        assert _ask(user.email, ip=f"10.1.0.{n}")["Location"] == reverse("password_reset_done")
    assert len(_outbox()) == 3


def test_one_address_is_capped_across_emails(make_user):
    user = make_user()
    for n in range(20):
        _ask(f"nobody{n}@example.com", ip="10.9.9.9")
    _ask(user.email, ip="10.9.9.9")
    assert _outbox() == []
    _ask(user.email, ip="10.9.9.8")
    assert len(_outbox()) == 1


def test_the_email_counter_ignores_case_and_spaces(make_user):
    user = make_user()
    for variant in (user.email, user.email.upper(), f" {user.email} ", user.email.title()):
        _ask(variant)
    assert len(_outbox()) == 3


def test_the_sign_in_page_links_to_the_reset():
    assert reverse("password_reset") in _get(Client(), reverse("login")).content.decode()


@override_settings(PASSWORD_RESET_ENABLED=False)
def test_while_disabled_there_is_no_link_and_no_page(make_user):
    user = make_user()
    assert reverse("password_reset") not in _get(Client(), reverse("login")).content.decode()
    for name in ("password_reset", "password_reset_done", "password_reset_complete"):
        assert _get(Client(), reverse(name)).status_code == 404
    assert _ask(user.email).status_code == 404 and _outbox() == []


@override_settings(PASSWORD_RESET_ENABLED=False)
def test_while_disabled_an_old_link_does_nothing(make_user):
    user = make_user()
    with override_settings(PASSWORD_RESET_ENABLED=True):
        _ask(user.email)
    assert _get(Client(), _link()).status_code == 404


def test_base_settings_expire_links_after_an_hour():
    assert importlib.import_module("config.settings.base").PASSWORD_RESET_TIMEOUT == 3600
