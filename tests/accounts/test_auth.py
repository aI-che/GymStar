"""Custom user (K8, K22), PBKDF2 hashing (docs/01 §4) and the 5 reference roles (K23)."""

import importlib

import pytest
from django.apps import apps
from django.conf import global_settings, settings
from django.contrib.auth import authenticate, get_user_model
from django.test import override_settings

from apps.accounts.models import Role, RoleName, User
from apps.accounts.roles import ROLES

from ._db import rejected

pytestmark = pytest.mark.django_db

# docs/09 "Rol bayrakları" table (K23).
EXPECTED_ROLE_FLAGS = {
    # role_name: (can_manage_billing, can_manage_classes, can_assign_workouts)
    "Owner": (True, True, True),
    "Manager": (True, True, False),
    "Receptionist": (True, False, False),
    "Trainer": (False, False, True),
    "Member": (False, False, False),
}


def test_auth_user_model_is_accounts_user():
    assert settings.AUTH_USER_MODEL == "accounts.User"
    assert get_user_model() is User


def test_admin_site_is_not_installed():
    assert not apps.is_installed("django.contrib.admin")  # K22
    assert apps.is_installed("django.contrib.postgres")  # K20


def test_five_roles_exist_after_migrate_with_flags():
    rows = Role.objects.values_list(
        "role_name", "can_manage_billing", "can_manage_classes", "can_assign_workouts"
    )
    assert {name: tuple(flags) for name, *flags in rows} == EXPECTED_ROLE_FLAGS


def test_create_user_defaults_to_member_and_hashes_password():
    user = User.objects.create_user(
        email="New.Member@Example.COM",
        password="s3cret-pass",  # noqa: S106
        first_name="New",
        last_name="Member",
    )
    user.refresh_from_db()
    assert user.role_name == RoleName.MEMBER
    assert user.email == "New.Member@example.com"  # domain normalised
    assert user.password != "s3cret-pass"  # noqa: S105
    assert user.check_password("s3cret-pass")
    assert user.is_active is True
    assert user.joined_at is not None  # db_default returned on INSERT
    assert not user.is_staff
    assert not user.has_perm("anything")


def test_create_user_requires_email():
    with pytest.raises(ValueError, match="email"):
        User.objects.create_user(email="", password="x", first_name="a", last_name="b")  # noqa: S106


def test_create_superuser_is_owner():
    owner = User.objects.create_superuser(
        email="owner@example.com",
        password="owner-pass",  # noqa: S106
        first_name="Gym",
        last_name="Owner",
    )
    assert owner.role_name == RoleName.OWNER
    assert owner.is_staff
    assert owner.has_perm("anything") and owner.has_module_perms("accounts")


def test_inactive_owner_has_no_permissions(make_user):
    owner = make_user(role=RoleName.OWNER, is_active=False)
    assert not owner.has_perm("anything")
    assert not owner.is_staff


def test_default_hasher_is_pbkdf2_sha256(make_user):
    user = make_user()
    with override_settings(PASSWORD_HASHERS=global_settings.PASSWORD_HASHERS):
        user.set_password("pbkdf2-check")
        user.save(update_fields=["password"])
        user.refresh_from_db()
        assert user.password.startswith("pbkdf2_sha256$")
        assert user.check_password("pbkdf2-check")


def test_login_lookup_is_case_insensitive(make_user):
    make_user(email="Login@Example.com")
    found = User.objects.get_by_natural_key("LOGIN@example.COM")
    assert found.email == "Login@example.com"
    user = authenticate(username="login@EXAMPLE.com", password="pw-12345")  # noqa: S106
    assert user is not None and user.pk == found.pk


def test_create_user_rejects_email_differing_only_in_case(make_user):
    make_user(email="Case@Example.com")
    with rejected("users_email_lower_uniq"):
        make_user(email="CASE@example.com")


def test_role_data_module_matches_migration_and_docs():
    """The importable ROLES (tests' fixture) and 0003's frozen copy must not drift."""
    migration = importlib.import_module("apps.accounts.migrations.0003_seed_roles")
    assert migration.ROLES == ROLES
    assert {name: flags for name, (_, *flags) in ROLES.items()} == {
        name: list(flags) for name, flags in EXPECTED_ROLE_FLAGS.items()
    }
    assert "audit logs (read-only)" in ROLES["Owner"][0]  # Owner never edits query_logs


def test_inactive_user_cannot_authenticate(make_user):
    make_user(email="gone@example.com", is_active=False)
    assert authenticate(username="gone@example.com", password="pw-12345") is None  # noqa: S106
