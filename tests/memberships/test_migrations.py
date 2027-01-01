"""Hand-written memberships migrations are reversible (RunSQL reverse_sql, docs/02 §3).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT identity_generation FROM information_schema.columns
               WHERE table_name = 'member_subscriptions' AND column_name = 'subscription_id'"""
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(confdeltype::text, '' ORDER BY conname)
               FROM pg_constraint
               WHERE contype = 'f' AND conrelid = 'member_subscriptions'::regclass"""
        )
        actions = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(proname, ',' ORDER BY proname) FROM pg_proc
               WHERE proname IN ('fn_local_today', 'fn_local_now', 'fn_lazy_unfreeze',
                                 'fn_to_local', 'fn_lazy_expire', 'sp_enroll_or_renew_member')"""
        )
        return identity, actions, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_memberships_migrations_reverse_and_reapply():
    full = (
        "ALWAYS",
        "rrr",
        "fn_lazy_expire,fn_lazy_unfreeze,fn_local_now,fn_local_today,fn_to_local,"
        "sp_enroll_or_renew_member",
    )
    assert _state() == full
    call_command("migrate", "memberships", "0001", database="default", verbosity=0)
    try:
        assert _state() == ("BY DEFAULT", "aaa", None)  # Django defaults, no functions
    finally:
        # Unapplying memberships also unapplies billing and facilities: re-apply all.
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
    with connection.cursor() as cur:
        cur.execute(
            "SELECT to_regclass('payments_and_pos'), to_regclass('vw_admin_monthly_revenue'),"
            " to_regclass('attendance_checkins'),"
            " (SELECT tgname FROM pg_trigger WHERE tgname = 'trg_validate_checkin_membership')"
        )
        assert None not in cur.fetchone()  # facilities depends on memberships too


def _lazy_sources() -> list[bool]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT prosrc LIKE '%ORDER BY subscription_id%FOR NO KEY UPDATE%' FROM pg_proc"
            " WHERE proname IN ('fn_lazy_expire', 'fn_lazy_unfreeze') ORDER BY proname"
        )
        return [ordered for (ordered,) in cur.fetchall()]


@pytest.mark.django_db(transaction=True)
def test_ordered_lock_migration_reverses_to_the_previous_functions():
    """0007 (K33 (10)) back to 0006: the original definitions, same signatures."""
    assert _lazy_sources() == [True, True]
    call_command("migrate", "memberships", "0006", database="default", verbosity=0)
    try:
        assert _lazy_sources() == [False, False]
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _lazy_sources() == [True, True]
