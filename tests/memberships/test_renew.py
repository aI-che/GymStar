"""renew_subscriptions (docs/04 K19, K30, K32 (6)): auto-renew Active subscriptions whose end
date has come, each in its own audited scope, re-checked under the member lock."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection

from apps.memberships.enrollment import renew_subscription
from apps.memberships.management.commands import renew_subscriptions as renew_command
from apps.memberships.models import MemberSubscription

from ._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)


def _renew() -> tuple[str, str]:
    out, err = StringIO(), StringIO()
    call_command("renew_subscriptions", stdout=out, stderr=err)
    return out.getvalue().strip(), err.getvalue().strip()


def _newer(sub) -> list[MemberSubscription]:
    return list(
        MemberSubscription.objects.filter(member_id=sub.member_id, start_date__gt=sub.end_date)
    )


def _receipt_methods(sub_id: int) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT payment_method, staff_id FROM payments_and_pos WHERE subscription_id = %s",
            [sub_id],
        )
        return cur.fetchall()


@pytest.fixture
def due(make_sub, make_user, make_plan, today):
    """An auto-renew subscription ending today; the member prefers Transfer."""
    member = make_user()
    member.preferred_payment_method = "Transfer"
    member.save()
    return make_sub(
        today - 30 * D, today, member, plan=make_plan(duration_days=30), auto_renew=True
    )


def test_due_subscription_is_renewed(due, today):
    assert _renew() == ("1 subscription(s) renewed, 0 failed.", "")
    [new] = _newer(due)
    assert (new.start_date, new.end_date, new.status) == (today + D, today + 31 * D, "Active")
    assert new.auto_renew is True  # the chain continues
    assert MemberSubscription.objects.filter(pk=new.pk, plan=due.plan).exists()
    assert _receipt_methods(new.pk) == [("Transfer", None)]  # online, preferred method
    old = MemberSubscription.objects.get(pk=due.pk)
    assert (old.status, old.auto_renew, old.end_date) == ("Active", True, today)  # unchanged


@pytest.mark.parametrize("preferred", ["Cash", None])
def test_cash_or_missing_preference_pays_by_card(due, preferred):
    due.member.preferred_payment_method = preferred
    due.member.save()
    _renew()
    [new] = _newer(due)
    assert _receipt_methods(new.pk) == [("Credit_Card", None)]


def test_missed_day_renews_from_today(make_sub, make_user, make_plan, today):
    old = make_sub(today - 30 * D, today - 2 * D, auto_renew=True)  # cron missed two days
    _renew()
    [new] = _newer(old)
    assert new.start_date == today


@pytest.mark.parametrize(
    ("end", "fields"),
    [
        (1, {"auto_renew": True}),  # not due yet
        (0, {"auto_renew": False}),
        (0, {"auto_renew": True, "status": "Expired"}),
        (0, {"auto_renew": True, "status": "Cancelled"}),
    ],
)
def test_not_due(make_sub, today, end, fields):
    sub = make_sub(today - 30 * D, today + end * D, **fields)
    assert _renew() == ("0 subscription(s) renewed, 0 failed.", "")
    assert _newer(sub) == []


@pytest.mark.parametrize("status", ["Active", "Pending", "Frozen"])
def test_member_with_a_later_period_is_skipped(due, make_sub, make_user, today, status):
    extra = {}
    if status == "Frozen":
        extra = {
            "freeze_start_date": today + 5 * D,
            "freeze_planned_end_date": today + 12 * D,
            "freeze_end_date": today + 12 * D,
            "frozen_by": make_user("Receptionist"),
        }
    make_sub(today + 5 * D, today + 35 * D, due.member, status=status, **extra)
    assert _renew() == ("0 subscription(s) renewed, 0 failed.", "")


def test_second_run_is_a_no_op(due):
    _renew()
    assert _renew() == ("0 subscription(s) renewed, 0 failed.", "")
    assert len(_newer(due)) == 1


def test_failure_is_isolated_reported_and_fails_the_command(due, make_sub, make_plan, today):
    broken = make_sub(today - 30 * D, today, plan=make_plan(is_active=False), auto_renew=True)
    with pytest.raises(CommandError, match="1 renewal"):
        call_command("renew_subscriptions", stdout=(out := StringIO()), stderr=(err := StringIO()))
    assert out.getvalue().strip() == "1 subscription(s) renewed, 1 failed."
    assert err.getvalue().strip() == f"subscription {broken.pk}: plan_inactive"
    assert broken.member.email not in err.getvalue()
    assert len(_newer(due)) == 1  # the good one is committed
    assert _newer(broken) == []
    assert _receipt_methods(broken.pk) == []


def test_two_concurrent_runs_renew_once(due):
    """K32 (6): both runs select the subscription, then queue on the member lock; the one
    that comes second re-checks under the lock and skips."""
    results = run_queued(
        "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE",
        [due.member_id],
        [_renew, _renew],
        waiting="%FROM users%FOR NO KEY UPDATE%",
    )
    assert sorted(results) == [  # type: ignore[type-var]
        ("0 subscription(s) renewed, 0 failed.", ""),
        ("1 subscription(s) renewed, 0 failed.", ""),
    ]
    [new] = _newer(due)
    assert new.status == "Active"
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM payments_and_pos")
        assert cur.fetchone() == (1,)


def test_renewal_is_audited_without_values(due):
    _renew()
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql, param_count, tx_status FROM query_logs")
        rows = cur.fetchall()
    assert ("CALL sp_enroll_or_renew_member(%s, %s, %s, %s)", 4, "COMMITTED") in rows
    assert not any(due.member.email in sql or "Transfer" in sql for sql, _, _ in rows)


def test_renewing_with_a_mismatched_member_writes_nothing(due, make_user):
    """R1: the (subscription, member) pair must match; otherwise no period, no receipt."""
    other = make_user()
    assert renew_subscription(due.pk, other.pk) is None
    assert _newer(due) == []
    assert not MemberSubscription.objects.filter(member=other).exists()
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM payments_and_pos")
        assert cur.fetchone() == (0,)


def test_database_errors_are_isolated_too(due, make_sub, make_user, today, monkeypatch):
    """T3: a non-business DatabaseError on one subscription is reported like a refusal."""
    member = make_user()
    broken = make_sub(today - 30 * D, today, member, auto_renew=True)
    real = renew_command.renew_subscription

    def flaky(subscription_id: int, member_id: int):
        if subscription_id == broken.pk:
            raise OperationalError("connection lost")
        return real(subscription_id, member_id)

    monkeypatch.setattr(renew_command, "renew_subscription", flaky)
    out, err = StringIO(), StringIO()
    with pytest.raises(CommandError):
        call_command("renew_subscriptions", stdout=out, stderr=err)
    assert out.getvalue().strip() == "1 subscription(s) renewed, 1 failed."
    assert err.getvalue().strip() == f"subscription {broken.pk}: OperationalError"
    assert len(_newer(due)) == 1
