"""Catalog checks: payments_and_pos matches docs/02 §1 (K13, K24, K26)."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

DOCUMENTED_COLUMNS = {
    "transaction_id": ("bigint", None, "NO"),
    "member_id": ("bigint", None, "YES"),
    "subscription_id": ("bigint", None, "YES"),
    "staff_id": ("bigint", None, "YES"),
    "transaction_type": ("character varying", 12, "NO"),
    "item_description": ("character varying", 200, "YES"),
    "amount": ("numeric", None, "NO"),
    "payment_method": ("character varying", 12, "NO"),
    "paid_at": ("timestamp with time zone", None, "NO"),
}


def _rows(sql: str, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def test_columns_match_docs():
    rows = _rows(
        """SELECT column_name, data_type, character_maximum_length, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'payments_and_pos'"""
    )
    assert {name: tuple(rest) for name, *rest in rows} == DOCUMENTED_COLUMNS


def test_amount_is_numeric_10_2():
    assert _rows(
        """SELECT numeric_precision, numeric_scale FROM information_schema.columns
           WHERE table_name = 'payments_and_pos' AND column_name = 'amount'"""
    ) == [(10, 2)]


def test_primary_key_is_identity_always():
    assert _rows(
        """SELECT is_identity, identity_generation FROM information_schema.columns
           WHERE table_name = 'payments_and_pos' AND column_name = 'transaction_id'"""
    ) == [("YES", "ALWAYS")]


def test_paid_at_defaults_to_now_in_the_database():
    assert _rows(
        """SELECT column_default FROM information_schema.columns
           WHERE table_name = 'payments_and_pos' AND column_name = 'paid_at'"""
    ) == [("now()",)]


def test_foreign_keys_match_docs():
    """Single-column FKs (K26) plus the composite FK of K13, all DEFERRABLE INITIALLY
    DEFERRED like Django's (RESTRICT itself is never deferred)."""
    rows = _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord), c.confrelid::regclass::text,
                  array_agg(af.attname::text ORDER BY k.ord), c.confdeltype,
                  c.condeferrable AND c.condeferred
           FROM pg_constraint c
           CROSS JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY AS k(att, fatt, ord)
           JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.att
           JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = k.fatt
           WHERE c.contype = 'f' AND c.conrelid = 'payments_and_pos'::regclass
           GROUP BY c.oid, c.confrelid, c.confdeltype, c.condeferrable, c.condeferred"""
    )
    assert sorted(rows) == sorted(
        [
            (["member_id"], "users", ["user_id"], "r", True),
            (["subscription_id"], "member_subscriptions", ["subscription_id"], "r", True),
            (["staff_id"], "users", ["user_id"], "n", True),  # ON DELETE SET NULL
            (
                ["subscription_id", "member_id"],
                "member_subscriptions",
                ["subscription_id", "member_id"],
                "r",
                True,
            ),
        ]
    )


def test_composite_fk_name_and_match_simple():
    assert _rows(
        """SELECT confmatchtype FROM pg_constraint
           WHERE conname = 'payments_and_pos_subscription_member_fk'"""
    ) == [("s",)]  # MATCH SIMPLE; the NULL gap is closed by a CHECK (K13)


def test_paid_at_index():
    assert _rows(
        """SELECT array_agg(a.attname::text ORDER BY k.ord)
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           WHERE i.indexrelid = 'payments_paid_at'::regclass"""
    ) == [(["paid_at"],)]
