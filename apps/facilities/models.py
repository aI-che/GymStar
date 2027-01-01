"""rooms_facilities and attendance_checkins exactly as docs/02 §1 (K24, K26, K33).

attendance_checkins.checkin_status has no default: Trigger 3 (trg_validate_checkin_membership,
migration 0003) always computes it and overwrites whatever an INSERT gives (K33 (4)).
Migration 0002 adds IDENTITY ALWAYS and the documented ON DELETE actions.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.db import SqlNow


class RoomStatus(models.TextChoices):
    OPEN = "Open"
    MAINTENANCE = "Maintenance"
    CLOSED = "Closed"


class AccessMethod(models.TextChoices):
    QR_PASS = "QR_Pass"  # noqa: S105 - an access method, not a password
    RFID_CARD = "RFID_Card"
    RECEPTION_DESK = "Reception_Desk"


class CheckinStatus(models.TextChoices):
    APPROVED = "Approved"
    REJECTED_EXPIRED = "Rejected_Expired"
    REJECTED_FROZEN = "Rejected_Frozen"
    REJECTED_CANCELLED = "Rejected_Cancelled"
    REJECTED_NO_SUB = "Rejected_No_Sub"


class Room(models.Model):
    room_id = models.BigAutoField(primary_key=True)
    room_name = models.CharField(max_length=60, unique=True)
    floor_zone = models.CharField(max_length=30, null=True, blank=True)  # noqa: DJ001
    max_capacity = models.SmallIntegerField()
    equipment_summary = models.TextField(null=True, blank=True)  # noqa: DJ001 - free text (S3)
    status = models.CharField(
        max_length=12, choices=RoomStatus.choices, default=RoomStatus.OPEN, db_default="Open"
    )

    objects: models.Manager["Room"] = models.Manager()

    class Meta:
        db_table = "rooms_facilities"
        constraints = [
            models.CheckConstraint(
                condition=Q(max_capacity__gt=0), name="rooms_max_capacity_positive"
            ),
            models.CheckConstraint(
                condition=Q(status__in=RoomStatus.values), name="rooms_status_valid"
            ),
        ]

    def __str__(self) -> str:
        return self.room_name


class Checkin(models.Model):
    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    member_id: int
    verified_by_id: int | None
    checkin_id = models.BigAutoField(primary_key=True)
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="checkins"
    )
    # NULL: turnstile scan (QR/RFID); the record outlives a deleted staff account.
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_checkins",
    )
    checkin_time = models.DateTimeField(db_default=SqlNow())
    checkout_time = models.DateTimeField(null=True, blank=True)
    access_method = models.CharField(max_length=15, choices=AccessMethod.choices)
    checkin_status = models.CharField(max_length=20, choices=CheckinStatus.choices)
    calories_estimated = models.SmallIntegerField(null=True, blank=True)

    objects: models.Manager["Checkin"] = models.Manager()

    class Meta:
        db_table = "attendance_checkins"
        constraints = [
            models.CheckConstraint(
                condition=Q(checkout_time__isnull=True) | Q(checkout_time__gt=F("checkin_time")),
                name="checkins_checkout_after_checkin",
            ),
            models.CheckConstraint(
                condition=Q(access_method__in=AccessMethod.values),
                name="checkins_access_method_valid",
            ),
            models.CheckConstraint(
                condition=Q(checkin_status__in=CheckinStatus.values),
                name="checkins_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(calories_estimated__gte=0), name="checkins_calories_non_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"Check-in {self.checkin_id} ({self.checkin_status})"
