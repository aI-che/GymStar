"""Trigger 4 trg_activate_sub_on_payment (docs/02 §3, K2): a Membership receipt turns its
Pending subscription Active; it never recalculates dates and never revives other states."""

from datetime import timedelta

import pytest
from django.db import connection

from apps.audit.transactions import audit_cli_execution, audited_atomic
from apps.memberships.models import MemberSubscription
from tests.accounts._db import rejected

from .test_constraints import pay

pytestmark = pytest.mark.django_db

D = timedelta(days=1)


def _sub_state(sub) -> tuple:
    sub.refresh_from_db()
    return sub.status, sub.start_date, sub.end_date


def _columns(sub) -> list[str]:
    return [f.attname for f in sub._meta.concrete_fields]


def _row(sub) -> tuple:
    """Every column of the subscription row."""
    fields = _columns(sub)
    return MemberSubscription.objects.filter(pk=sub.pk).values_list(*fields).get()


def _receipt(sub) -> int:
    return pay(transaction_type="Membership", subscription_id=sub.pk, member_id=sub.member_id)


def _payments() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM payments_and_pos")
        return cur.fetchone()[0]


def test_trigger_definition():
    with connection.cursor() as cur:
        cur.execute(
            """SELECT pg_get_triggerdef(oid) FROM pg_trigger
               WHERE tgname = 'trg_activate_sub_on_payment'
                 AND tgrelid = 'payments_and_pos'::regclass"""
        )
        [(definition,)] = cur.fetchall()
    assert "AFTER INSERT ON public.payments_and_pos FOR EACH ROW" in definition
    assert "WHEN (((new.transaction_type)::text = 'Membership'::text))" in definition
    assert definition.endswith("EXECUTE FUNCTION fn_activate_sub_on_payment()")


@pytest.mark.parametrize("start", [0, 10])  # starts today, or a renewal starting later
def test_membership_payment_activates_pending(make_sub, today, start):
    sub = make_sub(today + start * D, today + (start + 30) * D, status="Pending")
    _receipt(sub)
    assert _sub_state(sub) == ("Active", today + start * D, today + (start + 30) * D)  # K2


@pytest.mark.parametrize("status", ["Active", "Expired", "Cancelled"])
def test_other_states_are_left_alone(make_sub, today, status):
    """The ledger records the money; the trigger only performs Pending → Active."""
    sub = make_sub(today - 40 * D, today - 10 * D, status=status)
    before = _row(sub)
    _receipt(sub)
    assert _row(sub) == before  # Expired is not revived
    assert _payments() == 1


def test_frozen_subscription_stays_frozen(make_sub, make_user, today):
    sub = make_sub(
        today,
        today + 30 * D,
        status="Frozen",
        freeze_start_date=today,
        freeze_planned_end_date=today + 7 * D,
        freeze_end_date=today + 7 * D,
        frozen_by=make_user(),
    )
    before = _row(sub)
    _receipt(sub)
    assert _row(sub) == before  # not unfrozen
    assert _payments() == 1


@pytest.mark.parametrize("kind", ["POS_Sale", "PT_Package"])
def test_non_membership_payments_do_not_touch_subscriptions(make_sub, today, kind):
    sub = make_sub(today, today + 30 * D, status="Pending")
    before = _row(sub)
    pay(transaction_type=kind, member_id=sub.member_id)
    assert _row(sub) == before


def test_receipt_for_another_members_pending_subscription_fails(make_sub, make_user, today):
    """The trigger fires, but the deferred composite FK (K13) fails the transaction."""
    sub = make_sub(today, today + 30 * D, status="Pending")
    with rejected("payments_and_pos_subscription_member_fk"), connection.cursor() as cur:
        pay(transaction_type="Membership", subscription_id=sub.pk, member_id=make_user().pk)
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert _sub_state(sub)[0] == "Pending"
    assert _payments() == 0


def test_only_the_paid_subscription_changes(make_sub, make_user, today):
    member = make_user()
    paid = make_sub(today, today + 30 * D, member, status="Pending")
    other = make_sub(today + 31 * D, today + 61 * D, member, status="Pending")
    _receipt(paid)
    assert _sub_state(paid)[0] == "Active"
    assert _sub_state(other)[0] == "Pending"


def test_multi_row_insert_activates_each(make_sub, today):
    subs = [make_sub(today, today + 30 * D, status="Pending") for _ in range(3)]
    with connection.cursor() as cur:
        cur.execute(
            """INSERT INTO payments_and_pos
                   (transaction_type, subscription_id, member_id, amount, payment_method)
               SELECT 'Membership', subscription_id, member_id, 10, 'Cash'
               FROM member_subscriptions WHERE subscription_id = ANY(%s)""",
            [[s.pk for s in subs]],
        )
    assert {_sub_state(s)[0] for s in subs} == {"Active"}


def test_activation_overlapping_a_period_rolls_back_the_receipt(make_sub, make_user, today):
    """EXCLUDE (K4, K16) is the last guard: the receipt and the activation fail together."""
    member = make_user()
    make_sub(today, today + 30 * D, member)  # Active
    pending = make_sub(today + 30 * D, today + 60 * D, member, status="Pending")  # shares day 30
    with rejected("member_subs_no_overlapping_period"):
        _receipt(pending)
    assert _sub_state(pending)[0] == "Pending"
    assert _payments() == 0


def test_activation_changes_only_status(make_sub, today):
    """K2: dates, PT sessions and freeze columns are untouched."""
    sub = make_sub(today, today + 30 * D, status="Pending", remaining_pt_sessions=4)
    before = _row(sub)
    _receipt(sub)
    after = _row(sub)
    status_at = _columns(sub).index("status")
    assert after[status_at] == "Active"
    assert [a for i, a in enumerate(after) if i != status_at] == [
        b for i, b in enumerate(before) if i != status_at
    ]


@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_trigger_update_is_not_a_separate_audit_row(make_sub, today):
    """query_logs sees the statements Django sends; the trigger's UPDATE runs inside the
    INSERT (docs/01 §8)."""
    sub = make_sub(today, today + 30 * D, status="Pending")
    with audit_cli_execution(), audited_atomic():
        _receipt(sub)
    assert _sub_state(sub)[0] == "Active"
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql, param_count, tx_status FROM query_logs")
        rows = cur.fetchall()
    assert [r for r in rows if "member_subscriptions" in r[0]] == []
    [insert] = [r for r in rows if r[0].startswith("INSERT INTO payments_and_pos")]
    assert insert[1:] == (5, "COMMITTED")
