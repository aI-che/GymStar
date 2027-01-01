"""Every documented CHECK / UNIQUE / FK action on roles, users and trainer_specializations
(docs/02 §1) must be enforced by PostgreSQL itself, not only by Django validation."""

import datetime
from decimal import Decimal

import pytest
from django.db import connection

from apps.accounts.models import Role, RoleName, TrainerSpecialization

from ._db import rejected

pytestmark = pytest.mark.django_db


# --- roles -------------------------------------------------------------------------------


def test_role_name_check_rejects_unknown_role():
    with rejected("roles_role_name_valid"):
        Role.objects.create(role_name="Janitor")


def test_role_name_is_unique():
    with rejected("roles_role_name_key"):
        Role.objects.create(role_name=RoleName.OWNER)


# --- users -------------------------------------------------------------------------------


def test_email_unique_is_case_insensitive(make_user):
    make_user(email="Ayse@Example.com")
    with rejected("users_email_lower_uniq"):
        make_user(email="ayse@example.COM")


def test_email_exact_duplicate_rejected_by_lower_unique(make_user):
    make_user(email="dup@example.com")
    with rejected("users_email_lower_uniq"):
        make_user(email="dup@example.com")


def test_email_has_no_extra_plain_unique_constraint():
    """docs/02: only UNIQUE (lower(email)); auth.E003 is silenced instead (K28)."""
    with connection.cursor() as cur:
        cur.execute(
            """SELECT indexname FROM pg_indexes
               WHERE tablename = 'users' AND indexdef LIKE '%%UNIQUE%%'
                 AND indexdef ILIKE '%%email%%' ORDER BY indexname"""
        )
        assert [r[0] for r in cur.fetchall()] == ["users_email_lower_uniq"]


def test_gender_check(make_user):
    make_user(gender="Female")
    with rejected("users_gender_valid"):
        make_user(gender="female")


def test_birth_date_must_be_in_the_past(make_user):
    make_user(birth_date=datetime.date(2000, 1, 1))
    with rejected("users_birth_date_past"):
        make_user(birth_date=datetime.date.today() + datetime.timedelta(days=2))


def test_preferred_payment_method_check(make_user):
    make_user(preferred_payment_method="Credit_Card")
    with rejected("users_preferred_payment_method_valid"):
        make_user(preferred_payment_method="Bitcoin")


def test_emergency_contact_name_cannot_be_blank(make_user):
    with rejected("users_emergency_name_not_blank"):
        make_user(emergency_contact_name="   ", emergency_contact_phone="+90 555 123 4567")


@pytest.mark.parametrize("phone", ["+90 (555) 123-4567", "5551234", "0212 555 12 12"])
def test_emergency_contact_phone_accepts_valid_formats(make_user, phone):
    user = make_user(emergency_contact_name="Ali Veli", emergency_contact_phone=phone)
    assert user.pk is not None


@pytest.mark.parametrize("phone", ["12345", "phone-number", "++90 555 123 4567"])
def test_emergency_contact_phone_rejects_bad_formats(make_user, phone):
    with rejected("users_emergency_phone_format"):
        make_user(emergency_contact_name="Ali Veli", emergency_contact_phone=phone)


@pytest.mark.parametrize(
    "fields",
    [
        {"emergency_contact_name": "Ali Veli"},
        {"emergency_contact_phone": "+90 555 123 4567"},
    ],
)
def test_emergency_contact_is_both_or_neither(make_user, fields):
    with rejected("users_emergency_contact_both_or_neither"):
        make_user(**fields)


def test_emergency_contact_neither_is_allowed(make_user):
    user = make_user()
    assert user.emergency_contact_name is None and user.emergency_contact_phone is None


def test_role_delete_is_restricted_at_db_level(make_user):
    user = make_user(role=RoleName.TRAINER)
    with rejected("violates foreign key constraint"), connection.cursor() as cur:
        cur.execute("DELETE FROM roles WHERE role_id = %s", [user.role_id])


# --- trainer_specializations -------------------------------------------------------------


def _spec(trainer, **fields) -> TrainerSpecialization:
    fields.setdefault("certification_title", "NASM CPT")
    fields.setdefault("specialization_area", "Strength")
    return TrainerSpecialization.objects.create(trainer=trainer, **fields)


def test_specialization_area_check(make_user):
    trainer = make_user(role=RoleName.TRAINER)
    with rejected("trainer_spec_area_valid"):
        _spec(trainer, specialization_area="Pilates")


@pytest.mark.parametrize("rate", [Decimal("0.00"), Decimal("-10.00")])
def test_hourly_pt_rate_must_be_positive(make_user, rate):
    trainer = make_user(role=RoleName.TRAINER)
    with rejected("trainer_spec_hourly_rate_positive"):
        _spec(trainer, hourly_pt_rate=rate)


def test_hourly_pt_rate_may_be_null(make_user):
    spec = _spec(make_user(role=RoleName.TRAINER), hourly_pt_rate=None)
    assert spec.pk is not None


def test_trainer_certification_title_unique(make_user):
    trainer = make_user(role=RoleName.TRAINER)
    _spec(trainer, certification_title="ACE")
    _spec(make_user(role=RoleName.TRAINER), certification_title="ACE")  # other trainer: ok
    with rejected("trainer_spec_trainer_title_uniq"):
        _spec(trainer, certification_title="ACE", specialization_area="Yoga")


def test_deleting_trainer_cascades_specializations_at_db_level(make_user):
    trainer = make_user(role=RoleName.TRAINER)
    _spec(trainer, certification_title="A")
    _spec(trainer, certification_title="B", specialization_area="HIIT")
    with connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [trainer.pk])
    assert not TrainerSpecialization.objects.filter(trainer_id=trainer.pk).exists()
