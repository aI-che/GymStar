"""PostgreSQL rejects inconsistent ledger rows (docs/02 §1, K13). Raw SQL on purpose."""

from datetime import timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from tests.accounts._db import rejected

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def pay(**values) -> int:
    """INSERT a payments_and_pos row from column=value pairs; returns transaction_id."""
    values.setdefault("amount", "50.00")
    values.setdefault("payment_method", "Cash")
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with connection.cursor() as cur:
        cur.execute(
            f"INSERT INTO payments_and_pos ({cols}) VALUES ({marks}) RETURNING transaction_id",  # noqa: S608
            list(values.values()),
        )
        return cur.fetchone()[0]


@pytest.fixture
def sub(make_sub, today):
    return make_sub(today, today + 30 * D, status="Pending")


def test_valid_rows(sub, make_user):
    pay(transaction_type="Membership", subscription_id=sub.pk, member_id=sub.member_id)
    pay(transaction_type="POS_Sale", item_description="Protein bar")  # walk-in, no member
    pay(transaction_type="POS_Sale", member_id=sub.member_id)
    pay(
        transaction_type="PT_Package",
        member_id=sub.member_id,
        staff_id=make_user(RoleName.RECEPTIONIST).pk,
    )


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"transaction_type": "POS_Sale", "amount": "0.00"}, "payments_amount_positive"),
        ({"transaction_type": "POS_Sale", "amount": "-1.00"}, "payments_amount_positive"),
        ({"transaction_type": "Refund"}, "payments_type_valid"),
        ({"transaction_type": "POS_Sale", "payment_method": "Bitcoin"}, "payments_method_valid"),
        # Membership needs a subscription ...
        ({"transaction_type": "Membership"}, "payments_membership_iff_subscription"),
    ],
)
def test_checks(values, constraint):
    with rejected(constraint):
        pay(**values)


def test_only_membership_rows_carry_a_subscription(sub):
    for kind in ("POS_Sale", "PT_Package"):
        with rejected("payments_membership_iff_subscription"):
            pay(transaction_type=kind, subscription_id=sub.pk, member_id=sub.member_id)


def test_subscription_requires_member(sub):
    """K13: closes the MATCH SIMPLE gap (member_id NULL would skip the composite FK)."""
    with rejected("payments_subscription_needs_member"):
        pay(transaction_type="Membership", subscription_id=sub.pk)


def test_payment_cannot_point_at_another_members_subscription(sub, make_user):
    """K13 / D1: the composite FK ties the receipt to the subscription's own member."""
    with rejected("payments_and_pos_subscription_member_fk"), connection.cursor() as cur:
        pay(transaction_type="Membership", subscription_id=sub.pk, member_id=make_user().pk)
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # the FK is DEFERRABLE like Django's


def test_member_of_a_paid_subscription_cannot_change(sub, make_user):
    pay(transaction_type="Membership", subscription_id=sub.pk, member_id=sub.member_id)
    with rejected("payments_and_pos_subscription_member_fk"), connection.cursor() as cur:
        cur.execute(
            "UPDATE member_subscriptions SET member_id = %s WHERE subscription_id = %s",
            [make_user().pk, sub.pk],
        )
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_paid_subscription_cannot_be_deleted(sub):
    pay(transaction_type="Membership", subscription_id=sub.pk, member_id=sub.member_id)
    with rejected("payments_and_pos_subscription_id"), connection.cursor() as cur:
        cur.execute("DELETE FROM member_subscriptions WHERE subscription_id = %s", [sub.pk])


def test_paying_member_cannot_be_deleted(make_user):
    member = make_user()
    pay(transaction_type="POS_Sale", member_id=member.pk)
    with rejected("payments_and_pos_member_id"), connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [member.pk])


def test_deleting_staff_keeps_the_receipt(make_user):
    """staff_id is ON DELETE SET NULL (docs/02): the receipt survives its cashier."""
    staff = make_user(RoleName.RECEPTIONIST)
    tid = pay(transaction_type="POS_Sale", staff_id=staff.pk)
    with connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [staff.pk])
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute("SELECT staff_id FROM payments_and_pos WHERE transaction_id = %s", [tid])
        assert cur.fetchone() == (None,)


def test_paid_at_filled_by_the_database():
    tid = pay(transaction_type="POS_Sale")
    with connection.cursor() as cur:
        cur.execute("SELECT paid_at = now() FROM payments_and_pos WHERE transaction_id = %s", [tid])
        assert cur.fetchone() == (True,)
