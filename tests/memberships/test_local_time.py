"""fn_local_today() / fn_local_now() (docs/04 K15): Europe/Istanbul whatever the session's
TimeZone is. Django sessions run in UTC, so CURRENT_DATE would be yesterday after 00:00
local until 03:00. The 00:30 boundary acceptance test belongs to card E (check-in)."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

ZONES = ["UTC", "America/Los_Angeles", "Pacific/Kiritimati", "Europe/Istanbul"]


def _one(sql: str):
    with connection.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()


@pytest.mark.parametrize("zone", ZONES)
def test_local_today_ignores_session_time_zone(zone):
    """SET LOCAL is undone with the test's transaction."""
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('TimeZone', %s, true)", [zone])
    assert _one(
        "SELECT fn_local_today() = (now() AT TIME ZONE 'Europe/Istanbul')::date,"
        " fn_local_now() = now() AT TIME ZONE 'Europe/Istanbul',"
        " fn_local_now()::date = fn_local_today(), current_setting('TimeZone')"
    ) == (True, True, True, zone)


def test_values_do_not_depend_on_the_zone():
    seen = set()
    for zone in ZONES:
        with connection.cursor() as cur:
            cur.execute("SELECT set_config('TimeZone', %s, true)", [zone])
        seen.add(_one("SELECT fn_local_today(), fn_local_now()"))
    assert len(seen) == 1  # now() is the transaction start: one instant, one local value


def test_django_session_runs_in_utc():
    """Why the helpers exist: Django's connection TimeZone is UTC (USE_TZ=True)."""
    assert _one("SELECT current_setting('TimeZone')") == ("UTC",)


@pytest.mark.parametrize(
    ("utc_instant", "local_month"),
    [
        ("2026-01-31 22:00:00+00", "2026-02-01"),  # 1 Feb 01:00 Istanbul
        ("2026-01-31 20:59:00+00", "2026-01-01"),  # 31 Jan 23:59 Istanbul
        ("2025-12-31 21:30:00+00", "2026-01-01"),  # 1 Jan 00:30 Istanbul: new year
        ("2025-12-31 20:59:59+00", "2025-12-01"),  # 31 Dec 23:59:59 Istanbul
    ],
)
@pytest.mark.parametrize("zone", ["UTC", "America/New_York"])
def test_fn_to_local_month_boundaries(utc_instant, local_month, zone):
    """View 1 buckets paid_at by the local month (docs/04 K15, K31)."""
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('TimeZone', %s, true)", [zone])
        cur.execute(
            "SELECT date_trunc('month', fn_to_local(%s::timestamptz))::date::text",
            [utc_instant],
        )
        assert cur.fetchone() == (local_month,)


def test_fn_to_local_matches_fn_local_now():
    assert _one("SELECT fn_to_local(now()) = fn_local_now()") == (True,)
