"""class_schedules (docs/02 §1, docs/04 K34). Trigger 5 (class side) and Trigger 6 (room side)
keep max_participants <= rooms_facilities.max_capacity; two EXCLUDE constraints keep a room
and a trainer free of overlapping classes."""

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.db import models
from django.db.models import F, Func, Q

from apps.core.db import SqlNow
from apps.facilities.models import Room


class RecurrenceRule(models.TextChoices):
    NONE = "NONE", "None"
    WEEKLY = "WEEKLY", "Weekly"


class ScheduleStatus(models.TextChoices):
    SCHEDULED = "Scheduled", "Scheduled"
    COMPLETED = "Completed", "Completed"
    CANCELLED = "Cancelled", "Cancelled"


class DateTimeOf(Func):
    """`(date + time)`: a local wall-clock timestamp (K15)."""

    arg_joiner = " + "
    template = "(%(expressions)s)"
    output_field = models.DateTimeField()  # pyright: ignore[reportAssignmentType]  # stubs: cached_property; class attr is Django's Func pattern


class TsRange(Func):
    """SQL `tsrange(lower, upper)` with its default '[)' bounds (K34 (7)). The output field
    only satisfies Django; PostgreSQL types the expression as tsrange."""

    function = "tsrange"
    output_field = DateTimeRangeField()  # pyright: ignore[reportAssignmentType]  # stubs: cached_property; class attr is Django's Func pattern


def _slot() -> TsRange:
    return TsRange(
        DateTimeOf("schedule_date", "start_time"), DateTimeOf("schedule_date", "end_time")
    )


def _no_overlap(column: str, name: str) -> ExclusionConstraint:
    return ExclusionConstraint(
        name=name,
        index_type="gist",
        expressions=[(column, RangeOperators.EQUAL), (_slot(), RangeOperators.OVERLAPS)],
        condition=Q(status=ScheduleStatus.CANCELLED, _negated=True),
    )


class ClassSchedule(models.Model):
    schedule_id = models.BigAutoField(primary_key=True)
    trainer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="taught_classes"
    )
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="classes")
    # The first week of a WEEKLY series; the other weeks point at it (K34 (10)).
    parent_schedule = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="series_weeks"
    )
    class_title = models.CharField(max_length=100)
    category = models.CharField(max_length=30)
    schedule_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    recurrence_rule = models.CharField(
        max_length=6,
        choices=RecurrenceRule.choices,
        default=RecurrenceRule.NONE,
        db_default="NONE",
    )
    max_participants = models.SmallIntegerField()
    # Written only by Trigger 2 (card G); never a service input (K34 (11)).
    current_enrolled = models.SmallIntegerField(default=0, db_default=0)
    status = models.CharField(
        max_length=10,
        choices=ScheduleStatus.choices,
        default=ScheduleStatus.SCHEDULED,
        db_default="Scheduled",
    )

    objects: models.Manager["ClassSchedule"] = models.Manager()

    class Meta:
        db_table = "class_schedules"
        constraints = [
            models.CheckConstraint(
                condition=Q(end_time__gt=F("start_time")), name="class_schedules_end_after_start"
            ),
            models.CheckConstraint(
                condition=Q(recurrence_rule__in=RecurrenceRule.values),
                name="class_schedules_recurrence_valid",
            ),
            models.CheckConstraint(
                condition=Q(max_participants__gt=0),
                name="class_schedules_max_participants_positive",
            ),
            models.CheckConstraint(
                condition=Q(
                    ("current_enrolled__gte", 0),
                    ("current_enrolled__lte", F("max_participants")),
                ),
                name="class_schedules_enrolled_in_range",
            ),
            models.CheckConstraint(
                condition=Q(status__in=ScheduleStatus.values),
                name="class_schedules_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(parent_schedule__isnull=True)
                | Q(recurrence_rule=RecurrenceRule.WEEKLY),
                name="class_schedules_parent_needs_weekly",
            ),
            models.CheckConstraint(
                condition=Q(parent_schedule__isnull=True)
                | Q(parent_schedule=F("schedule_id"), _negated=True),
                name="class_schedules_parent_not_self",
            ),
            _no_overlap("room", "class_schedules_room_no_overlap"),
            _no_overlap("trainer", "class_schedules_trainer_no_overlap"),
        ]
        indexes = [
            models.Index(fields=["schedule_date", "start_time"], name="class_schedules_date_start"),
        ]

    def __str__(self) -> str:
        return f"{self.class_title} {self.schedule_date} {self.start_time}"


# --- Kart G: bookings (docs/02 class_bookings, K35) ----------------------------------------


class BookingStatus(models.TextChoices):
    BOOKED = "Booked", "Booked"
    ATTENDED = "Attended", "Attended"
    CANCELLED = "Cancelled", "Cancelled"
    NO_SHOW = "No_Show", "No show"


class ClassBooking(models.Model):
    """Trigger 1 decides eligibility and transitions; Trigger 2 keeps
    class_schedules.current_enrolled = non-cancelled bookings (D2, K14)."""

    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    member_id: int
    schedule_id: int

    booking_id = models.BigAutoField(primary_key=True)
    schedule = models.ForeignKey(ClassSchedule, on_delete=models.CASCADE, related_name="bookings")
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="class_bookings"
    )
    booking_status = models.CharField(
        max_length=10,
        choices=BookingStatus.choices,
        default=BookingStatus.BOOKED,
        db_default="Booked",
    )
    booked_at = models.DateTimeField(db_default=SqlNow())
    checked_in_at = models.DateTimeField(null=True, blank=True)

    objects: models.Manager["ClassBooking"] = models.Manager()

    class Meta:
        db_table = "class_bookings"
        constraints = [
            models.CheckConstraint(
                condition=Q(booking_status__in=BookingStatus.values),
                name="class_bookings_status_valid",
            ),
            models.UniqueConstraint(
                fields=["schedule", "member"], name="class_bookings_schedule_member_key"
            ),
        ]
        indexes = [
            models.Index(fields=["member", "booking_status"], name="class_bookings_member_status"),
        ]

    def __str__(self) -> str:
        return f"Booking {self.booking_id} ({self.booking_status})"


class TrainerDailyRoster(models.Model):
    """View 2 vw_trainer_daily_roster (db/sql/vw_trainer_daily_roster.sql), read-only; one row
    per class in every status. FR-TRN-01 order lives here, not in the view (K35 (5))."""

    schedule_id = models.BigIntegerField(primary_key=True)
    schedule_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    class_title = models.CharField(max_length=100)
    category = models.CharField(max_length=30)
    status = models.CharField(max_length=10, choices=ScheduleStatus.choices)
    trainer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.DO_NOTHING, related_name="+"
    )
    trainer_first_name = models.CharField(max_length=150)
    trainer_last_name = models.CharField(max_length=150)
    room = models.ForeignKey(Room, on_delete=models.DO_NOTHING, related_name="+")
    room_name = models.CharField(max_length=60)
    max_participants = models.SmallIntegerField()
    current_enrolled = models.SmallIntegerField()
    remaining_capacity = models.IntegerField()
    attended_count = models.BigIntegerField()
    no_show_count = models.BigIntegerField()
    attendance_rate = models.DecimalField(max_digits=9, decimal_places=4, null=True)

    objects: models.Manager["TrainerDailyRoster"] = models.Manager()

    class Meta:
        managed = False
        db_table = "vw_trainer_daily_roster"
        ordering = ("schedule_date", "start_time", "schedule_id")

    def __str__(self) -> str:
        return f"{self.schedule_date} {self.start_time} {self.class_title}"
