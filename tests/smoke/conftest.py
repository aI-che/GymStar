"""Playwright smoke tests (Kart L4; docs/04 K40): a real Chromium against live_server on the
throwaway test database. Set SMOKE_SHOTS=<dir> to save a full-page screenshot per step."""

import os
from pathlib import Path

import pytest

from tests.memberships.conftest import make_plan, make_sub, make_user, today

__all__ = ["make_plan", "make_sub", "make_user", "today"]

# Playwright's sync API runs an event loop in this thread; Django's ORM refuses to run
# beside one unless told it is safe (it is: the loop only drives the browser).
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

PASSWORD = "pw-12345"  # noqa: S105 - the throwaway password of tests.memberships make_user


@pytest.fixture
def shot(page):
    target = os.environ.get("SMOKE_SHOTS")

    def _shot(name: str) -> None:
        if target:
            Path(target).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(target) / f"{name}.png"), full_page=True)

    return _shot


@pytest.fixture
def login(page, live_server):
    def _login(user) -> None:
        page.goto(f"{live_server.url}/accounts/login/")
        page.get_by_label("Email").fill(user.email)
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()

    return _login
