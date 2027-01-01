"""NFR-06 [PDF §3.1]: query_logs holds only the SQL template and param_count, never values."""

import pytest
from django.contrib.auth import authenticate
from django.db import connection

from apps.accounts.models import User
from apps.audit.transactions import audit_cli_execution, audited_atomic

from ._audit import run

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

EMAIL = "zz.leak-probe.7731@example.org"
PASSWORD = "Pw-LeakProbe-93kx!"  # noqa: S105 - test value that must never be logged
PHONE = "+90 555 731 0042"
EMERGENCY = "Leakprobe Contactname"


def _count_containing(text: str) -> int:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM query_logs WHERE strpos(lower(sanitized_sql), lower(%s)) > 0",
            [text],
        )
        return cur.fetchone()[0]


def test_no_parameter_value_password_or_pii_reaches_query_logs():
    with audit_cli_execution():
        with audited_atomic():
            user = User.objects.create_user(
                email=EMAIL,
                password=PASSWORD,
                first_name="Leakprobefirst",
                last_name="Leakprobelast",
                phone=PHONE,
                emergency_contact_name=EMERGENCY,
                emergency_contact_phone=PHONE,
            )
        assert authenticate(username=EMAIL, password=PASSWORD) == user
        User.objects.filter(email__iexact=EMAIL).update(phone="+90 555 000 9999")

    with connection.cursor() as cur:
        cur.execute(
            """SELECT param_count, tx_status FROM query_logs
               WHERE query_type = 'INSERT' AND sanitized_sql LIKE 'INSERT INTO "users"%%'"""
        )
        inserts = cur.fetchall()
    assert len(inserts) == 1
    assert inserts[0][0] >= 7 and inserts[0][1] == "COMMITTED"

    stored_hash = User.objects.get(pk=user.pk).password
    for secret in (
        EMAIL,
        "leak-probe",
        PASSWORD,
        stored_hash,
        stored_hash.split("$")[-1],
        PHONE,
        "555 000 9999",
        EMERGENCY,
        "Leakprobefirst",
        "Leakprobelast",
    ):
        assert _count_containing(secret) == 0, secret


def test_inline_literals_are_masked_before_storage():
    with audit_cli_execution():
        run(
            "SELECT 'literal.leak@example.org', %s, E'esc\\'aped.leak@example.org',"
            " $$dollar.leak@example.org$$, $t$tagged.leak@example.org$t$ /* pv-literal */",
            [1],
        )
    with connection.cursor() as cur:
        cur.execute(
            "SELECT sanitized_sql FROM query_logs WHERE sanitized_sql LIKE %s", ["%pv-lit%"]
        )
        assert cur.fetchall() == [("SELECT '?', %s, '?', '?', '?' /* pv-literal */",)]
    assert _count_containing("leak@example.org") == 0


@pytest.mark.parametrize(
    ("sql", "masked"),
    [
        ("INSERT INTO t VALUES (%s, %s, 'Booked')", "INSERT INTO t VALUES (%s, %s, '?')"),
        ("SELECT 'O''Brien', %s", "SELECT '?', %s"),
        ('SELECT "it\'s" FROM t WHERE a = %s', 'SELECT "it\'s" FROM t WHERE a = %s'),
        ("SELECT 1 /* it's a comment */, %s", "SELECT 1 /* it's a comment */, %s"),
        ("SELECT 1 -- it's\n, %s", "SELECT 1 -- it's\n, %s"),
        ("SELECT 1 -- c\r, 'cr.secret'", "SELECT 1 -- c\r, '?'"),  # \r ends a comment
        ("SELECT 1 -- c\r\n, 'crlf.secret'", "SELECT 1 -- c\r\n, '?'"),
        ("SELECT e'a\\'b', name FROM t", "SELECT '?', name FROM t"),
        ("SELECT type'x'", "SELECT type'?'"),
        ("SELECT $fn$ body ' $fn$, %s", "SELECT '?', %s"),
        ("SELECT 'unterminated secret", "SELECT '?'"),
        ("DO $$ BEGIN RAISE 'x'; END $$", "DO '?'"),
        ("SELECT %s, %s", "SELECT %s, %s"),
    ],
)
def test_mask_literals(sql, masked):
    from apps.audit.sanitize import mask_literals

    assert mask_literals(sql) == masked


def test_literal_after_a_carriage_return_comment_is_masked_end_to_end():
    """PostgreSQL ends `--` comments at \r too, so the literal below is real SQL and must
    be masked; before the fix the comment pattern swallowed it up to the next \n."""
    with audit_cli_execution():
        run("SELECT 1 /* pv-cr */ -- note\r, 'cr.leak@example.org'")
    assert _count_containing("cr.leak@example.org") == 0
    with connection.cursor() as cur:
        cur.execute("SELECT sanitized_sql FROM query_logs WHERE sanitized_sql LIKE '%%pv-cr%%'")
        assert cur.fetchall() == [("SELECT 1 /* pv-cr */ -- note\r, '?'",)]
