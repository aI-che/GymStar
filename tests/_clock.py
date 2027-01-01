"""A fixed now() for one test transaction (docs/04 K33 (9)); production has no clock hook.

`testclock.now()` shadows pg_catalog.now() through SET LOCAL search_path, so the unqualified
now() inside fn_local_today()/fn_local_now() returns the given instant. Everything is created
inside the test's own transaction and disappears with its rollback; on exit the search_path
is restored at once."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from django.db import connection


@contextmanager
def local_clock(utc_instant: str) -> Iterator[None]:
    instant = datetime.fromisoformat(utc_instant)
    if instant.tzinfo is None:
        raise ValueError("local_clock() needs an aware instant, e.g. '2026-01-31 21:30:00+00'")
    with connection.cursor() as cur:
        cur.execute("SELECT current_setting('search_path')")
        (saved,) = cur.fetchone()
        cur.execute("CREATE SCHEMA testclock")
        cur.execute(
            "CREATE FUNCTION testclock.now() RETURNS timestamptz LANGUAGE sql STABLE"
            f" AS $$ SELECT '{instant.isoformat()}'::timestamptz $$"
        )
        cur.execute("SELECT set_config('search_path', 'testclock, pg_catalog, public', true)")
    try:
        yield
    finally:
        with connection.cursor() as cur:
            cur.execute("SELECT set_config('search_path', %s, true)", [saved])
            cur.execute("DROP SCHEMA testclock CASCADE")
