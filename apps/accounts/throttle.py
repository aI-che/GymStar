"""Failure throttles (final security review R-1, R-3; docs/07 §9).

Counters live in the `throttle` cache (a file cache shared by the workers of one host; no
database table, docs/02 keeps 16). Keys are SHA-256 hashes, so cache files hold no e-mail or
address. A counter expires WINDOW_SECONDS after its last failure (each failure re-sets the
timeout). Increments are not atomic across processes: a parallel burst can get a few extra
tries, never an unlimited number."""

import hashlib

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import caches

WINDOW_SECONDS = 900
LOCK_MESSAGE = "Too many failed sign-in attempts. Try again in 15 minutes."


class Throttle:
    def __init__(self, scope: str, limit: int) -> None:
        self.scope, self.limit = scope, limit

    def key(self, *parts: str) -> str:
        digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
        return f"{self.scope}:{digest}"

    def blocked(self, *parts: str) -> bool:
        return int(caches["throttle"].get(self.key(*parts), 0)) >= self.limit

    def hit(self, *parts: str) -> None:
        cache, key = caches["throttle"], self.key(*parts)
        cache.set(key, int(cache.get(key, 0)) + 1, WINDOW_SECONDS)

    def reset(self, *parts: str) -> None:
        caches["throttle"].delete(self.key(*parts))


LOGIN_ACCOUNT = Throttle("login-account", 5)  # per (e-mail, client address)
LOGIN_ADDRESS = Throttle("login-address", 50)  # per client address, any e-mail
MEMBER_LOOKUP = Throttle("member-lookup", 20)  # failed member lookups per trainer (R-3)


def client_ip(request) -> str:
    """REMOTE_ADDR; behind a trusted proxy the last X-Forwarded-For entry (the one that proxy
    appended). Earlier entries are client-controlled and never used."""
    if getattr(settings, "LOGIN_THROTTLE_TRUST_X_FORWARDED_FOR", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        last = forwarded.rsplit(",", 1)[-1].strip()
        if last:
            return last
    return request.META.get("REMOTE_ADDR", "")


def _account(value: object) -> str:
    return str(value or "").strip().lower()


class ThrottledAuthenticationForm(AuthenticationForm):
    """Django's login form; a locked (account, address) or address is refused before the
    password is checked, with one message whether or not the account exists."""

    throttled = False
    lock_message = LOCK_MESSAGE

    def clean(self):
        email, ip = _account(self.data.get("username")), client_ip(self.request)
        if LOGIN_ACCOUNT.blocked(email, ip) or LOGIN_ADDRESS.blocked(ip):
            self.throttled = True
            raise forms.ValidationError(LOCK_MESSAGE, code="throttled")
        try:
            cleaned = super().clean()
        except forms.ValidationError:
            LOGIN_ACCOUNT.hit(email, ip)
            LOGIN_ADDRESS.hit(ip)
            raise
        # Only a real sign-in resets: clean() also returns when the password field already
        # failed (empty or missing), and that must not wipe the count.
        if self.user_cache is not None:
            LOGIN_ACCOUNT.reset(email, ip)
        return cleaned
