"""Hand-written accounts migrations are reversible (RunSQL reverse_sql, RunPython reverse_code).

Runs only on the throwaway test database created by pytest."""

import pytest
from django.core.management import call_command
from django.db import connection


def _state() -> tuple:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT identity_generation FROM information_schema.columns
               WHERE table_name = 'users' AND column_name = 'user_id'"""
        )
        identity = cur.fetchone()[0]
        cur.execute(
            """SELECT string_agg(confdeltype::text, '' ORDER BY conrelid::regclass::text)
               FROM pg_constraint WHERE contype = 'f'
                 AND conrelid IN ('users'::regclass, 'trainer_specializations'::regclass)"""
        )
        actions = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM roles")
        return identity, actions, cur.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_accounts_migrations_reverse_and_reapply():
    call_command("migrate", "accounts", "0001", database="default", verbosity=0)
    assert _state() == ("BY DEFAULT", "aa", 0)  # Django defaults: NO ACTION FKs, no roles
    call_command("migrate", "accounts", database="default", verbosity=0)
    assert _state() == ("ALWAYS", "cr", 5)  # trainer_specializations CASCADE, users RESTRICT
