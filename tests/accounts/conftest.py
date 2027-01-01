import itertools

import pytest

from apps.accounts.models import Role, RoleName, User

_seq = itertools.count(1)


@pytest.fixture
def make_user(db):
    """Create a user with a unique email; `role` is a RoleName value (default Member)."""

    def _make(role: str = RoleName.MEMBER, **fields) -> User:
        n = next(_seq)
        fields.setdefault("email", f"user{n}@example.com")
        fields.setdefault("first_name", "Test")
        fields.setdefault("last_name", f"User{n}")
        return User.objects.create_user(
            password="pw-12345",  # noqa: S106 - throwaway test password
            role=Role.objects.get(role_name=role),
            **fields,
        )

    return _make
