"""payments_and_pos exactly as docs/02 §1 (K13, K24, K26): one ledger for memberships, POS
sales and PT packages.

The composite FK (subscription_id, member_id) → member_subscriptions cannot be declared in
Django 5.2; migration 0002 adds it with RunSQL, together with IDENTITY ALWAYS and the
documented ON DELETE actions.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.accounts.models import PaymentMethod
from apps.core.db import SqlNow


class TransactionType(models.TextChoices):
    MEMBERSHIP = "Membership"
    POS_SALE = "POS_Sale"
    PT_PACKAGE = "PT_Package"


class Payment(models.Model):
    # FK id attributes for the type checker (django-stubs without the mypy plugin)
    member_id: int | None  # NULL: walk-in POS sale without an account
    staff_id: int | None
    transaction_id = models.BigAutoField(primary_key=True)
    # NULL: walk-in POS customer without an account.
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    subscription = models.ForeignKey(
        "memberships.MemberSubscription",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    # NULL: online payment (no cashier); the receipt outlives a deleted staff account.
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_payments",
    )
    transaction_type = models.CharField(max_length=12, choices=TransactionType.choices)
    item_description = models.CharField(max_length=200, null=True, blank=True)  # noqa: DJ001
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=12, choices=PaymentMethod.choices)
    paid_at = models.DateTimeField(db_default=SqlNow())

    objects: models.Manager["Payment"] = models.Manager()

    class Meta:
        db_table = "payments_and_pos"
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payments_amount_positive"),
            models.CheckConstraint(
                condition=Q(transaction_type__in=TransactionType.values),
                name="payments_type_valid",
            ),
            models.CheckConstraint(
                condition=Q(payment_method__in=PaymentMethod.values),
                name="payments_method_valid",
            ),
            # (transaction_type = 'Membership') = (subscription_id IS NOT NULL)
            models.CheckConstraint(
                condition=Q(transaction_type=TransactionType.MEMBERSHIP, subscription__isnull=False)
                | Q(
                    Q(transaction_type=TransactionType.MEMBERSHIP, _negated=True),
                    subscription__isnull=True,
                ),
                name="payments_membership_iff_subscription",
            ),
            # K13: MATCH SIMPLE skips the composite FK when member_id is NULL.
            models.CheckConstraint(
                condition=Q(subscription__isnull=True) | Q(member__isnull=False),
                name="payments_subscription_needs_member",
            ),
        ]
        indexes = [models.Index(fields=["paid_at"], name="payments_paid_at")]

    def __str__(self) -> str:
        return f"{self.transaction_type} {self.amount}"


class MonthlyRevenue(models.Model):
    """View 1 vw_admin_monthly_revenue (read-only; db/sql/vw_admin_monthly_revenue.sql)."""

    pk = models.CompositePrimaryKey("revenue_month", "transaction_type", "payment_method")
    revenue_month = models.DateField()
    transaction_type = models.CharField(max_length=12, choices=TransactionType.choices)
    payment_method = models.CharField(max_length=12, choices=PaymentMethod.choices)
    transaction_count = models.BigIntegerField()
    total_amount = models.DecimalField(max_digits=20, decimal_places=2)
    active_plan_count = models.BigIntegerField()

    objects: models.Manager["MonthlyRevenue"] = models.Manager()

    class Meta:
        managed = False
        db_table = "vw_admin_monthly_revenue"

    def __str__(self) -> str:
        return f"{self.revenue_month} {self.transaction_type} {self.payment_method}"
