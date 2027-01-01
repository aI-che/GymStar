"""membership_plans and member_subscriptions exactly as docs/02 §1 (K4, K11, K16, K20, K24).

Every CHECK / UNIQUE / EXCLUDE lives in Meta.constraints so PostgreSQL enforces it. Primary
keys become GENERATED ALWAYS AS IDENTITY and the documented ON DELETE RESTRICT actions are
put into the DB by migration 0002 (apps.core.db helpers).
"""

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeBoundary, RangeOperators
from django.db import models
from django.db.models import F, Q
from django.db.models.lookups import Range

from apps.core.db import DateDiff, DateRange


class SubscriptionStatus(models.TextChoices):
    PENDING = "Pending"
    ACTIVE = "Active"
    EXPIRED = "Expired"
    FROZEN = "Frozen"
    CANCELLED = "Cancelled"


# Statuses that hold a member's period: at most one such subscription per day (K4, K16).
PERIOD_STATUSES = (SubscriptionStatus.ACTIVE, SubscriptionStatus.FROZEN)
FREEZE_COLUMNS = (
    "freeze_start_date",
    "freeze_planned_end_date",
    "freeze_end_date",
    "frozen_by",
)


class MembershipPlan(models.Model):
    plan_id = models.BigAutoField(primary_key=True)
    plan_name = models.CharField(max_length=60)
    duration_days = models.IntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    max_classes_per_week = models.SmallIntegerField(null=True, blank=True)  # NULL = unlimited
    includes_pt_sessions = models.SmallIntegerField(default=0, db_default=0)
    is_active = models.BooleanField(default=True, db_default=True)

    objects: models.Manager["MembershipPlan"] = models.Manager()

    class Meta:
        db_table = "membership_plans"
        constraints = [
            models.UniqueConstraint(fields=["plan_name"], name="membership_plans_plan_name_key"),
            models.CheckConstraint(
                condition=Q(duration_days__gt=0), name="membership_plans_duration_positive"
            ),
            models.CheckConstraint(
                condition=Q(price__gt=0), name="membership_plans_price_positive"
            ),
            models.CheckConstraint(
                condition=Q(max_classes_per_week__gte=0),
                name="membership_plans_max_classes_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(includes_pt_sessions__gte=0),
                name="membership_plans_pt_sessions_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return self.plan_name


class MemberSubscription(models.Model):
    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    member_id: int
    plan_id: int
    subscription_id = models.BigAutoField(primary_key=True)
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="subscriptions"
    )
    plan = models.ForeignKey(MembershipPlan, on_delete=models.PROTECT, related_name="subscriptions")
    start_date = models.DateField()
    end_date = models.DateField()  # inclusive (K16)
    status = models.CharField(max_length=12, choices=SubscriptionStatus.choices)
    auto_renew = models.BooleanField(default=False, db_default=False)
    remaining_pt_sessions = models.SmallIntegerField(default=0, db_default=0)
    # Freeze (K11): all four set together; freeze_end_date is the real end (early unfreeze).
    freeze_start_date = models.DateField(null=True, blank=True)
    freeze_planned_end_date = models.DateField(null=True, blank=True)
    freeze_end_date = models.DateField(null=True, blank=True)
    frozen_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="frozen_subscriptions",
    )

    objects: models.Manager["MemberSubscription"] = models.Manager()

    class Meta:
        db_table = "member_subscriptions"
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__gt=F("start_date")), name="member_subs_end_after_start"
            ),
            models.CheckConstraint(
                condition=Q(status__in=SubscriptionStatus.values), name="member_subs_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(remaining_pt_sessions__gte=0),
                name="member_subs_pt_sessions_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(**{f"{c}__isnull": True for c in FREEZE_COLUMNS})
                | Q(**{f"{c}__isnull": False for c in FREEZE_COLUMNS}),
                name="member_subs_freeze_all_or_none",
            ),
            models.CheckConstraint(
                condition=Range(DateDiff("freeze_planned_end_date", "freeze_start_date"), (7, 30)),
                name="member_subs_freeze_planned_7_30_days",
            ),
            models.CheckConstraint(
                # Positional (lookup, value) pairs keep this order (kwargs would be sorted).
                condition=Q(
                    ("freeze_start_date__lte", F("freeze_end_date")),
                    ("freeze_end_date__lte", F("freeze_planned_end_date")),
                    ("freeze_start_date__gte", F("start_date")),
                ),
                name="member_subs_freeze_dates_ordered",
            ),
            models.CheckConstraint(
                condition=Q(status=SubscriptionStatus.FROZEN, _negated=True)
                | Q(freeze_start_date__isnull=False),
                name="member_subs_frozen_has_freeze_dates",
            ),
            # Target of the composite FK from payments_and_pos (K13, card D).
            models.UniqueConstraint(
                fields=["subscription_id", "member"], name="member_subs_id_member_key"
            ),
            ExclusionConstraint(
                name="member_subs_no_overlapping_period",
                index_type="gist",
                expressions=[
                    ("member", RangeOperators.EQUAL),
                    (
                        DateRange(
                            "start_date",
                            "end_date",
                            RangeBoundary(inclusive_lower=True, inclusive_upper=True),
                        ),
                        RangeOperators.OVERLAPS,
                    ),
                ],
                condition=Q(status__in=PERIOD_STATUSES),
            ),
        ]
        indexes = [
            models.Index(
                fields=["member", "status", "end_date"], name="member_subs_member_status_end"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.member_id}:{self.plan_id} {self.status}"
