"""The 5 reference roles (K23) survive Django's flush after transactional tests.

pytest-django runs all non-transactional DB tests before transactional ones, so the case that
breaks without the autouse fixture in tests/conftest.py is "transactional test after a
transactional test". Order inside this module is preserved, so test 1 flushes before test 2."""

import pytest

from apps.accounts.models import Role

ROLE_NAMES = {"Owner", "Manager", "Receptionist", "Trainer", "Member"}


@pytest.mark.django_db(transaction=True)
def test_1_transactional_test_flushes_tables_at_teardown():
    assert set(Role.objects.values_list("role_name", flat=True)) == ROLE_NAMES


@pytest.mark.django_db(transaction=True)
def test_2_next_transactional_test_still_finds_five_roles():
    assert set(Role.objects.values_list("role_name", flat=True)) == ROLE_NAMES


@pytest.mark.django_db
def test_3_normal_test_finds_five_roles():
    assert Role.objects.count() == 5
