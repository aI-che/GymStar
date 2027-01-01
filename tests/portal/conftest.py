"""Portal tests reuse the membership fixtures (users of every role, plans, subscriptions)."""

from typing import Any, cast

import pytest
from django.http import HttpResponse
from django.test import Client

from tests.memberships.conftest import make_plan, make_sub, make_user, today

__all__ = ["client_for", "get", "make_plan", "make_sub", "make_user", "post", "today"]


def get(client: Client, url: str, **kw: Any) -> HttpResponse:
    return cast(HttpResponse, client.get(url, **kw))


def post(client: Client, url: str, data: dict | None = None, **kw: Any) -> HttpResponse:
    return cast(HttpResponse, client.post(url, data or {}, **kw))


@pytest.fixture
def client_for(make_user):
    """A logged-in test client for a role (or an existing user); returns (client, user)."""

    def _make(role_or_user):
        user = make_user(role_or_user) if isinstance(role_or_user, str) else role_or_user
        client = Client()
        client.force_login(user)
        return client, user

    return _make
