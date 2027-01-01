"""R-1 (final security review): sign-in attempts are throttled (docs/07 §9).

5 failures per (e-mail, client IP) or 50 per client IP within the window lock further
attempts, even with the right password; the message never says whether the account exists."""

import importlib

import pytest
from django.contrib.auth import get_user
from django.core.cache import caches
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts import throttle
from tests.portal.conftest import post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
GOOD = "pw-12345"  # make_user's password  # noqa: S105
LOCKED = "Too many failed sign-in attempts"


@pytest.fixture(autouse=True)
def _clean_throttle():
    caches["throttle"].clear()
    yield
    caches["throttle"].clear()


def _login(client: Client, email: str, password: str, ip: str = "10.0.0.1", **extra):
    return post(client, reverse("login"), {"username": email, "password": password},
                       REMOTE_ADDR=ip, **extra)  # fmt: skip


def _signed_in(client: Client) -> bool:
    return get_user(client).is_authenticated  # type: ignore[arg-type]


def _fail(email: str, times: int, ip: str = "10.0.0.1") -> None:
    for _ in range(times):
        _login(Client(), email, "wrong-password", ip)


def test_five_failures_lock_the_account_from_that_address(make_user):
    user = make_user()
    _fail(user.email, 5)
    client = Client()
    response = _login(client, user.email, GOOD)
    assert LOCKED in response.content.decode() and not _signed_in(client)


def test_four_failures_still_allow_the_right_password(make_user):
    user = make_user()
    _fail(user.email, 4)
    client = Client()
    _login(client, user.email, GOOD)
    assert _signed_in(client)


def test_success_resets_the_account_counter(make_user):
    user = make_user()
    _fail(user.email, 4)
    _login(Client(), user.email, GOOD)
    _fail(user.email, 4)
    client = Client()
    _login(client, user.email, GOOD)
    assert _signed_in(client)


def test_the_lock_is_per_account_and_address(make_user):
    victim, other = make_user(), make_user()
    _fail(victim.email, 5, ip="10.0.0.1")
    elsewhere, neighbour = Client(), Client()
    _login(elsewhere, victim.email, GOOD, ip="10.0.0.2")  # attacker cannot lock the victim out
    _login(neighbour, other.email, GOOD, ip="10.0.0.1")
    assert _signed_in(elsewhere) and _signed_in(neighbour)


def test_many_accounts_from_one_address_lock_that_address(make_user):
    user = make_user()
    for n in range(10):
        _fail(f"nobody{n}@example.com", 5, ip="10.9.9.9")
    client = Client()
    response = _login(client, user.email, GOOD, ip="10.9.9.9")
    assert LOCKED in response.content.decode() and not _signed_in(client)


def test_email_case_and_spaces_do_not_reset_the_count(make_user):
    user = make_user()
    variants = (user.email, user.email.upper(), f" {user.email} ", user.email.title(), user.email)
    for variant in variants:
        _login(Client(), variant, "wrong-password")
    client = Client()
    _login(client, user.email, GOOD)
    assert not _signed_in(client)


def test_unknown_and_known_accounts_get_the_same_lock_message(make_user):
    user = make_user()
    _fail(user.email, 5)
    _fail("ghost@example.com", 5)
    known = _login(Client(), user.email, "x").content.decode()
    unknown = _login(Client(), "ghost@example.com", "x").content.decode()
    assert LOCKED in known and LOCKED in unknown


def test_cache_keys_hold_no_email():
    key = throttle.LOGIN_ACCOUNT.key("person@example.com", "10.0.0.1")
    assert "person" not in key and "example" not in key and "10.0.0.1" not in key


def test_forwarded_for_is_ignored_unless_trusted(make_user):
    user = make_user()
    _fail(user.email, 5, ip="10.0.0.1")
    spoofed = Client()
    _login(spoofed, user.email, GOOD, ip="10.0.0.1", HTTP_X_FORWARDED_FOR="10.7.7.7")
    assert not _signed_in(spoofed)


@override_settings(LOGIN_THROTTLE_TRUST_X_FORWARDED_FOR=True)
def test_trusted_proxy_uses_the_last_forwarded_address(make_user):
    user = make_user()
    for _ in range(5):
        _login(Client(), user.email, "wrong", ip="10.0.0.254",
               HTTP_X_FORWARDED_FOR="1.1.1.1, 10.1.1.1")  # fmt: skip
    other_client = Client()
    _login(other_client, user.email, GOOD, ip="10.0.0.254", HTTP_X_FORWARDED_FOR="10.2.2.2")
    assert _signed_in(other_client)  # a different real client behind the same proxy


def test_base_settings_share_the_throttle_between_workers():
    base = importlib.import_module("config.settings.base")
    cache = base.CACHES["throttle"]
    assert cache["BACKEND"] == "django.core.cache.backends.filebased.FileBasedCache"
    assert cache["TIMEOUT"] == throttle.WINDOW_SECONDS == 900


@override_settings(LOGIN_THROTTLE_TRUST_X_FORWARDED_FOR=True)
def test_rotating_the_spoofable_forwarded_entries_does_not_escape(make_user):
    user = make_user()
    for n in range(5):
        _login(Client(), user.email, "wrong", ip="10.0.0.254",
               HTTP_X_FORWARDED_FOR=f"203.0.113.{n}, 10.1.1.1")  # fmt: skip
    client = Client()
    _login(client, user.email, GOOD, ip="10.0.0.254", HTTP_X_FORWARDED_FOR="198.51.100.9, 10.1.1.1")
    assert not _signed_in(client)


@pytest.mark.parametrize("data", [{"password": ""}, {}], ids=["empty", "missing"])
def test_a_post_without_a_password_does_not_reset_the_count(make_user, data):
    """AuthenticationForm.clean() returns without error when the password
    field failed, so the reset ran and a 5-try limit became ~48 tries per address."""
    user = make_user()
    _fail(user.email, 4)
    post(Client(), reverse("login"), {"username": user.email, **data}, REMOTE_ADDR="10.0.0.1")
    _fail(user.email, 1)
    client = Client()
    _login(client, user.email, GOOD)
    assert not _signed_in(client)


def test_the_throttle_cache_does_not_cull_live_locks():
    """The default MAX_ENTRIES (300) culled a third of the locks early."""
    base = importlib.import_module("config.settings.base")
    assert base.CACHES["throttle"]["OPTIONS"]["MAX_ENTRIES"] >= 10000
