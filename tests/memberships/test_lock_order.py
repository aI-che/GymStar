"""Lock order (docs/04 K33 (8)): every per-member writer of subscriptions locks the member's
users row (FOR NO KEY UPDATE) first. While another session holds it, these wait there;
the bulk forms (member None) do not take it."""

from datetime import timedelta

import pytest
from django.db import connection

from apps.accounts.models import RoleName
from apps.memberships.models import MemberSubscription
from apps.memberships.services import (
    freeze_subscription,
    lazy_expire,
    lazy_unfreeze,
    unfreeze_subscription_early,
)
from tests.audit._audit import in_thread, plain_atomic

from ._concurrency import run_queued

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
USERS_LOCK = "SELECT 1 FROM users WHERE user_id = %s FOR NO KEY UPDATE"
USERS_WAIT = "%FROM users%FOR NO KEY UPDATE%"


def _frozen(make_sub, make_user, today, freeze_end: int):
    return make_sub(
        today - 10 * D,
        today + 25 * D,
        status="Frozen",
        freeze_start_date=today - 7 * D,
        freeze_planned_end_date=today + 5 * D,
        freeze_end_date=today + freeze_end * D,
        frozen_by=make_user(RoleName.RECEPTIONIST),
    )


def test_freeze_waits_for_the_member_lock(make_sub, make_user, today):
    sub = make_sub(today - 5 * D, today + 25 * D)
    staff = make_user(RoleName.RECEPTIONIST)
    [result] = run_queued(
        USERS_LOCK,
        [sub.member_id],
        [lambda: freeze_subscription(sub.pk, 10, staff.pk)],
        waiting=USERS_WAIT,
    )
    assert result is None
    assert MemberSubscription.objects.get(pk=sub.pk).status == "Frozen"


@pytest.mark.parametrize("freeze_end", [5, 0])  # a running freeze / one already due
def test_early_unfreeze_waits_for_the_member_lock(make_sub, make_user, today, freeze_end):
    sub = _frozen(make_sub, make_user, today, freeze_end)
    [result] = run_queued(
        USERS_LOCK, [sub.member_id], [lambda: unfreeze_subscription_early(sub.pk)], USERS_WAIT
    )
    assert result is None
    assert MemberSubscription.objects.get(pk=sub.pk).status == "Active"


def test_member_lazy_unfreeze_waits_for_the_member_lock(make_sub, make_user, today):
    sub = _frozen(make_sub, make_user, today, 0)
    assert run_queued(
        USERS_LOCK, [sub.member_id], [lambda: lazy_unfreeze(sub.member_id)], USERS_WAIT
    ) == [1]


def test_member_lazy_expire_waits_for_the_member_lock(make_sub, today):
    sub = make_sub(today - 30 * D, today - D)
    assert run_queued(
        USERS_LOCK, [sub.member_id], [lambda: lazy_expire(sub.member_id)], USERS_WAIT
    ) == [1]


def test_bulk_lazy_functions_do_not_take_the_member_lock(make_sub, make_user, today):
    expired = make_sub(today - 30 * D, today - D)
    due = _frozen(make_sub, make_user, today, 0)
    with plain_atomic(), connection.cursor() as cur:
        cur.execute(USERS_LOCK, [expired.member_id])
        cur.execute(USERS_LOCK, [due.member_id])
        # Runs to the end on another session while both member rows stay locked here.
        assert in_thread(lambda: (lazy_expire(), lazy_unfreeze())) == (1, 1)
