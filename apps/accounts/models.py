"""roles, users and trainer_specializations exactly as docs/02 §1 (K8, K22, K24, K25, K28).

Every CHECK / UNIQUE lives in Meta.constraints so PostgreSQL enforces it. Primary keys are
switched to GENERATED ALWAYS AS IDENTITY and the documented ON DELETE actions are put into
the DB by migration 0002 (apps.core.db helpers).
"""

from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models
from django.db.models import Q
from django.db.models.functions import Length, Lower
from django.db.models.lookups import GreaterThan

from apps.core.db import CurrentDate, SqlNow

from .managers import UserManager


class RoleName(models.TextChoices):
    OWNER = "Owner"
    MANAGER = "Manager"
    RECEPTIONIST = "Receptionist"
    TRAINER = "Trainer"
    MEMBER = "Member"


class Gender(models.TextChoices):
    MALE = "Male"
    FEMALE = "Female"
    OTHER = "Other"


class PaymentMethod(models.TextChoices):
    CREDIT_CARD = "Credit_Card"
    CASH = "Cash"
    TRANSFER = "Transfer"


class SpecializationArea(models.TextChoices):
    HYPERTROPHY = "Hypertrophy"
    REHAB = "Rehab"
    HIIT = "HIIT"
    YOGA = "Yoga"
    STRENGTH = "Strength"
    MOBILITY = "Mobility"


class Role(models.Model):
    role_id = models.BigAutoField(primary_key=True)
    role_name = models.CharField(max_length=30, choices=RoleName.choices)
    description = models.TextField(null=True, blank=True)  # noqa: DJ001
    can_manage_billing = models.BooleanField(default=False, db_default=False)
    can_manage_classes = models.BooleanField(default=False, db_default=False)
    can_assign_workouts = models.BooleanField(default=False, db_default=False)

    objects: models.Manager["Role"] = models.Manager()

    class Meta:
        db_table = "roles"
        constraints = [
            models.UniqueConstraint(fields=["role_name"], name="roles_role_name_key"),
            models.CheckConstraint(
                condition=Q(role_name__in=RoleName.values), name="roles_role_name_valid"
            ),
        ]

    def __str__(self) -> str:
        return self.role_name


# Nullable VARCHAR columns below are documented as NULL-able (docs/02) and the CHECKs rely on
# IS NULL, so Django's "empty string instead of NULL" convention does not apply (DJ001).
class User(AbstractBaseUser):
    user_id = models.BigAutoField(primary_key=True)
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="users")
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    email = models.EmailField(max_length=254)
    password = models.CharField(max_length=128, db_column="password_hash")
    phone = models.CharField(max_length=20, null=True, blank=True)  # noqa: DJ001
    gender = models.CharField(  # noqa: DJ001
        max_length=10, null=True, blank=True, choices=Gender.choices
    )
    birth_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_default=True)
    joined_at = models.DateTimeField(db_default=SqlNow())
    emergency_contact_name = models.CharField(  # noqa: DJ001
        max_length=120, null=True, blank=True
    )
    emergency_contact_phone = models.CharField(  # noqa: DJ001
        max_length=20, null=True, blank=True
    )
    preferred_payment_method = models.CharField(  # noqa: DJ001
        max_length=12, null=True, blank=True, choices=PaymentMethod.choices
    )

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    class Meta:
        db_table = "users"
        constraints = [
            # Only UNIQUE (lower(email)) as documented; auth.E003 is silenced in settings (K28).
            models.UniqueConstraint(Lower("email"), name="users_email_lower_uniq"),
            models.CheckConstraint(
                condition=Q(gender__in=Gender.values), name="users_gender_valid"
            ),
            models.CheckConstraint(
                condition=Q(birth_date__lt=CurrentDate()), name="users_birth_date_past"
            ),
            models.CheckConstraint(
                condition=Q(emergency_contact_name__isnull=True)
                | Q(
                    GreaterThan(Length(models.Func("emergency_contact_name", function="BTRIM")), 0)
                ),
                name="users_emergency_name_not_blank",
            ),
            models.CheckConstraint(
                condition=Q(emergency_contact_phone__isnull=True)
                | Q(emergency_contact_phone__regex=r"^\+?[0-9 ()-]{7,20}$"),
                name="users_emergency_phone_format",
            ),
            models.CheckConstraint(
                condition=Q(
                    emergency_contact_name__isnull=True, emergency_contact_phone__isnull=True
                )
                | Q(emergency_contact_name__isnull=False, emergency_contact_phone__isnull=False),
                name="users_emergency_contact_both_or_neither",
            ),
            models.CheckConstraint(
                condition=Q(preferred_payment_method__in=PaymentMethod.values),
                name="users_preferred_payment_method_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.email

    @property
    def role_name(self) -> str:
        return self.role.role_name

    @property
    def is_owner(self) -> bool:
        return bool(self.is_active) and self.role_name == RoleName.OWNER

    # Django auth compatibility without PermissionsMixin (K22). The admin site is not
    # installed; the Owner plays the superuser part. Detailed RBAC uses roles.can_* (card I).
    @property
    def is_staff(self) -> bool:
        return self.is_owner

    def has_perm(self, perm: str, obj: object = None) -> bool:
        return self.is_owner

    def has_perms(self, perm_list, obj: object = None) -> bool:
        return all(self.has_perm(perm, obj) for perm in perm_list)

    def has_module_perms(self, app_label: str) -> bool:
        return self.is_owner


class TrainerSpecialization(models.Model):
    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    trainer_id: int
    spec_id = models.BigAutoField(primary_key=True)
    trainer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="specializations")
    certification_title = models.CharField(max_length=120)
    specialization_area = models.CharField(max_length=30, choices=SpecializationArea.choices)
    hourly_pt_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    bio = models.TextField(null=True, blank=True)  # noqa: DJ001

    objects: models.Manager["TrainerSpecialization"] = models.Manager()

    class Meta:
        db_table = "trainer_specializations"
        constraints = [
            models.CheckConstraint(
                condition=Q(specialization_area__in=SpecializationArea.values),
                name="trainer_spec_area_valid",
            ),
            models.CheckConstraint(
                condition=Q(hourly_pt_rate__gt=0), name="trainer_spec_hourly_rate_positive"
            ),
            models.UniqueConstraint(
                fields=["trainer", "certification_title"], name="trainer_spec_trainer_title_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.certification_title} ({self.specialization_area})"
