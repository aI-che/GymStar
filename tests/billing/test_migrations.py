"""Hand-written billing migrations are reversible (RunSQL reverse_sql).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT identity_generation FROM information_schema.columns
               WHERE table_name = 'payments_and_pos' AND column_name = 'transaction_id'"""
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(confdeltype::text, '' ORDER BY conname), count(*)
               FROM pg_constraint
               WHERE contype = 'f' AND conrelid = 'payments_and_pos'::regclass"""
        )
        actions = cur.fetchone()
        cur.execute(
            """SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_activate_sub_on_payment'"""
        )
        triggers = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = 'fn_activate_sub_on_payment'")
        trigger_functions = cur.fetchone()[0]
        # SP 1 (memberships 0006) depends on billing: unapplying billing removes it too.
        cur.execute("SELECT count(*) FROM pg_proc WHERE proname = 'sp_enroll_or_renew_member'")
        procedures = cur.fetchone()[0]
        cur.execute("SELECT to_regclass('vw_admin_monthly_revenue') IS NOT NULL")
        return identity, *actions, triggers, trigger_functions, procedures, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_billing_migrations_reverse_and_reapply():
    full = _state()
    assert full[0] == "ALWAYS" and full[2:] == (4, 1, 1, 1, True)
    call_command("migrate", "billing", "0001", database="default", verbosity=0)
    try:
        assert _state() == ("BY DEFAULT", "aaa", 3, 0, 0, 0, False)  # Django defaults only
    finally:
        call_command("migrate", database="default", verbosity=0)
    assert _state() == full
