"""Catalog checks: membership tables and SQL functions match docs/02 §1/§3 (K11, K15, K16, K24)."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

DOCUMENTED_COLUMNS = {
    "membership_plans": {
        "plan_id": ("bigint", None, "NO"),
        "plan_name": ("character varying", 60, "NO"),
        "duration_days": ("integer", None, "NO"),
        "price": ("numeric", None, "NO"),
        "max_classes_per_week": ("smallint", None, "YES"),
        "includes_pt_sessions": ("smallint", None, "NO"),
        "is_active": ("boolean", None, "NO"),
    },
    "member_subscriptions": {
        "subscription_id": ("bigint", None, "NO"),
        "member_id": ("bigint", None, "NO"),
        "plan_id": ("bigint", None, "NO"),
        "start_date": ("date", None, "NO"),
        "end_date": ("date", None, "NO"),
        "status": ("character varying", 12, "NO"),
        "auto_renew": ("boolean", None, "NO"),
        "remaining_pt_sessions": ("smallint", None, "NO"),
        "freeze_start_date": ("date", None, "YES"),
        "freeze_planned_end_date": ("date", None, "YES"),
        "freeze_end_date": ("date", None, "YES"),
        "frozen_by_id": ("bigint", None, "YES"),
    },
}


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


@pytest.mark.parametrize("table", sorted(DOCUMENTED_COLUMNS))
def test_columns_match_docs(table):
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = %s""",
        [table],
    )
    assert {name: tuple(rest) for name, *rest in rows} == DOCUMENTED_COLUMNS[table]


def test_price_is_numeric_10_2():
    assert _rows(
        """SELECT numeric_precision, numeric_scale FROM information_schema.columns
           WHERE table_name = 'membership_plans' AND column_name = 'price'"""
    ) == [(10, 2)]


@pytest.mark.parametrize(
    ("table", "column"),
    [("membership_plans", "plan_id"), ("member_subscriptions", "subscription_id")],
)
def test_primary_key_is_identity_always(table, column):
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [("YES", "ALWAYS")]


@pytest.mark.parametrize(
    ("table", "column", "default"),
    [
        ("membership_plans", "includes_pt_sessions", "0"),
        ("membership_plans", "is_active", "true"),
        ("member_subscriptions", "auto_renew", "false"),
        ("member_subscriptions", "remaining_pt_sessions", "0"),
    ],
)
def test_documented_defaults_live_in_the_database(table, column, default):
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        [table, column],
    ) == [(default,)]


@pytest.mark.parametrize(
    ("column", "ref_table"),
    [("member_id", "users"), ("plan_id", "membership_plans"), ("frozen_by_id", "users")],
)
def test_foreign_keys_are_on_delete_restrict(column, ref_table):
    assert _rows(
        """SELECT c.confrelid::regclass::text, c.confdeltype
           FROM pg_constraint c
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
           WHERE c.contype = 'f' AND c.conrelid = 'member_subscriptions'::regclass
             AND a.attname = %s""",
        [column],
    ) == [(ref_table, "r")]


def _constraint_def(name: str) -> tuple[str, str]:
    [(contype, definition)] = _rows(
        "SELECT contype, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s",
        [name],
    )
    return contype, definition


def test_exclusion_constraint_matches_docs():
    """K16: the period range is inclusive ('[]'); only Active/Frozen hold a period."""
    contype, definition = _constraint_def("member_subs_no_overlapping_period")
    assert contype == "x"
    assert definition.startswith("EXCLUDE USING gist (member_id WITH =,")
    assert "daterange(start_date, end_date, '[]'::text) WITH &&" in definition
    assert "'Active'" in definition and "'Frozen'" in definition
    assert "'Pending'" not in definition


def test_unique_subscription_member_pair_for_the_payments_fk():
    assert _constraint_def("member_subs_id_member_key") == (
        "u",
        "UNIQUE (subscription_id, member_id)",
    )


def test_freeze_length_check_uses_day_difference():
    contype, definition = _constraint_def("member_subs_freeze_planned_7_30_days")
    assert contype == "c"
    assert "freeze_planned_end_date - freeze_start_date" in definition
    assert ">= 7" in definition and "<= 30" in definition


def test_eligibility_index_columns():
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           WHERE i.indexrelid = 'member_subs_member_status_end'::regclass"""
    ) == [(["member_id", "status", "end_date"],)]


@pytest.mark.parametrize(
    ("signature", "volatility", "result"),
    [
        ("fn_local_today()", "s", "date"),
        ("fn_local_now()", "s", "timestamp without time zone"),
        ("fn_lazy_unfreeze(bigint)", "v", "integer"),
        ("fn_lazy_expire(bigint)", "v", "integer"),
        ("fn_to_local(timestamp with time zone)", "i", "timestamp without time zone"),
    ],
)
def test_sql_functions_installed(signature, volatility, result):
    assert _rows(
        """SELECT provolatile, pg_get_function_result(oid)
           FROM pg_proc WHERE oid = %s::regprocedure""",
        [signature],
    ) == [(volatility, result)]
