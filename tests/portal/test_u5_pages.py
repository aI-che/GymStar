"""U5 (docs/15 §6): classes week view, room and plan cards, revenue island data, SQL audit
log (filters, paging, per-minute counts; still templates only, never values)."""

import json
from datetime import time, timedelta

import pytest
from django.db import connections
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.audit import panel
from apps.core.templatetags.labels import label
from apps.scheduling.services import create_class
from tests.portal.conftest import get
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)


@pytest.fixture
def manager(client_for):
    return client_for(RoleName.MANAGER)


def _next_monday(today):
    return today + timedelta(days=7 - today.weekday())


def _class(make_user, room, day, title="Spin", cap=10):
    coach = make_user(RoleName.TRAINER)
    return create_class(coach.pk, room, title, "Cardio", day, time(18), time(19), cap)


def test_week_view_lists_the_chosen_week(manager, make_user, today):
    client, _ = manager
    room = insert("rooms_facilities", room_name="Week Room", max_capacity=20)
    monday = _next_monday(today)
    _class(make_user, room, monday + 2 * D, "Wednesday Spin")
    _class(make_user, room, monday + 9 * D, "Later Yoga")
    body = get(client, reverse("staff_classes"), data={"week": monday.isoformat()}).content
    page = body.decode()
    assert "Wednesday Spin" in page and "Later Yoga" not in page
    assert f"?week={(monday + 7 * D).isoformat()}" in page  # next-week link
    assert "0/10 booked" in page and "Manage" in page


def test_week_view_handles_bad_and_mid_week_dates(manager, today):
    client, _ = manager
    this_monday = today - timedelta(days=today.weekday())
    for value in ("nonsense", "9999-01-01", (this_monday + 3 * D).isoformat()):
        page = get(client, reverse("staff_classes"), data={"week": value}).content.decode()
        assert f"{this_monday:%d %b}" in page, value


def test_receptionist_sees_classes_without_manage(client_for, make_user, today):
    client, _ = client_for(RoleName.RECEPTIONIST)
    room = insert("rooms_facilities", room_name="Desk Room", max_capacity=20)
    monday = _next_monday(today)
    _class(make_user, room, monday, "Desk Spin")
    page = get(client, reverse("staff_classes"), data={"week": monday.isoformat()}).content
    assert b"Desk Spin" in page and b"Manage" not in page and b"Schedule a class" not in page


def test_plan_cards_count_current_members(manager, make_plan, make_sub, make_user, today):
    client, _ = manager
    plan = make_plan(plan_name="Card Plan")
    make_sub(today - 2 * D, today + 20 * D, make_user(), plan=plan)
    make_sub(today - 60 * D, today - 30 * D, make_user(), plan=plan, status="Expired")
    page = get(client, reverse("staff_plans")).content.decode()
    at = page.index("Card Plan")
    card = page[at : page.index("</article>", at)]
    assert "Members now</dt><dd>1<" in card and "Periods sold</dt><dd>2<" in card


def test_room_cards_count_classes_this_week(manager, make_user, today):
    client, _ = manager
    room = insert("rooms_facilities", room_name="Busy Room", max_capacity=20)
    _class(make_user, room, today + D)
    page = get(client, reverse("staff_rooms")).content.decode()
    at = page.index("Busy Room")
    assert "next 7 days</dt><dd>1<" in page[at : page.index("</article>", at)]


def test_revenue_island_gets_every_row(client_for, make_plan, make_user):
    from apps.memberships.enrollment import enroll_or_renew_member

    client, me = client_for(RoleName.OWNER)
    enroll_or_renew_member(make_user().pk, make_plan(price="80.00").pk, "Credit_Card", me.pk)
    page = get(client, reverse("staff_revenue")).content.decode()
    start = page.index(">", page.index('id="revenue-data"')) + 1
    data = json.loads(page[start : page.index("</script>", start)])
    assert data["rows"][0]["amount"] == 80.0 and data["rows"][0]["method"] == "Credit_Card"
    assert ">Credit card<" in page  # readable code labels in the table


def test_label_filter():
    assert (label("POS_Sale"), label("Rejected_No_Sub"), label("Odd_Code"), label(None)) == (
        "Shop sale", "Refused: no membership", "Odd Code", "")  # fmt: skip


def _log(user_id, sql, kind="SELECT", status="COMMITTED"):
    # The test's own statements stay in its open transaction, so write rows as the audit role
    # (INSERT only: no RETURNING, the role cannot read query_logs back).
    with connections["audit_log"].cursor() as cur:
        cur.execute(
            "INSERT INTO query_logs (executed_by_user_id, sanitized_sql, param_count, query_type,"
            " tx_status) VALUES (%s, %s, 1, %s, %s)",
            [user_id, sql, kind, status],
        )


# The audit role's rows must be committed to be seen from the app connection.
@pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])
def test_audit_filters_and_paging(client_for):
    client, owner = client_for(RoleName.OWNER)
    _log(owner.pk, 'SELECT "users"."email" FROM "users" WHERE "users"."id" = %s')
    _log(owner.pk, 'INSERT INTO "query_logs" VALUES (%s)', kind="INSERT", status="ERROR")
    _log(owner.pk + 1, 'SELECT 1 FROM "rooms_facilities" WHERE id = %s')
    url = reverse("audit_query_logs_data")
    data = json.loads(get(client, url, data={"type": "SELECT", "user": owner.pk}).content)
    assert data["total"] > 0
    assert {r["type"] for r in data["rows"]} == {"SELECT"}
    assert {r["user"] for r in data["rows"]} == {owner.pk}
    assert set(data["rows"][0]) == {"id", "at", "at_text", "user", "type", "status", "params",
                                    "ms", "sql"}  # fmt: skip
    minutes = data["minutes"]
    assert sum(m["count"] for m in minutes) >= 3 and sum(m["failed"] for m in minutes) >= 1
    one = json.loads(get(client, url, data={"q": "query_logs", "size": "50"}).content)
    assert all("query_logs" in r["sql"].lower() for r in one["rows"])


def test_audit_parse_drops_unknown_values():
    f = panel.parse({"type": "DROP", "status": "x", "user": "12a", "q": "a\x00b", "size": "7"})
    assert (f.type, f.status, f.user, f.q, f.size) == ("", "", "", "ab", 50)


def test_audit_page_without_javascript_and_guard(client_for):
    client, _ = client_for(RoleName.OWNER)
    page = get(client, reverse("audit_query_logs"), data={"type": "SELECT"}).content.decode()
    assert 'data-island="audit-log"' in page and "<option selected>SELECT</option>" in page
    manager, _ = client_for(RoleName.MANAGER)
    assert get(manager, reverse("audit_query_logs_data")).status_code == 403
