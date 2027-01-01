"""The business day as the database sees it (fn_local_today(), docs/04 K15)."""

from datetime import date

from django.db import connection


def local_today() -> date:
    with connection.cursor() as cur:
        cur.execute("SELECT fn_local_today()")
        return cur.fetchone()[0]
