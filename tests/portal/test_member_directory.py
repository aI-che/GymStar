"""U4 (docs/15 §6): members directory (state filter, word search, sort, paging, JSON endpoint
for the Data Grid), member page summary, and the check-in desk's search and decision card."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.portal import member_directory as directory
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])

D = timedelta(days=1)


@pytest.fixture
def desk(client_for):
    return client_for(RoleName.RECEPTIONIST)


@pytest.fixture
def people(make_user, make_sub, today):
    """One member per state."""
    active, soon, renewed, frozen, lapsed, never, later = (make_user() for _ in range(7))
    make_sub(today - 5 * D, today + 25 * D, active)
    make_sub(today - 25 * D, today + 2 * D, soon)
    make_sub(today - 25 * D, today + 2 * D, renewed)
    make_sub(today + 3 * D, today + 33 * D, renewed)  # paid ahead: Active (Trigger 4)
    make_sub(today - 10 * D, today + 25 * D, frozen, status="Frozen",
             freeze_start_date=today - 2 * D, freeze_planned_end_date=today + 5 * D,
             freeze_end_date=today + 5 * D, frozen_by=make_user(RoleName.RECEPTIONIST))  # fmt: skip
    make_sub(today - 60 * D, today - 30 * D, lapsed, status="Expired")
    make_sub(today + 5 * D, today + 35 * D, later)  # first period starts later
    make_sub(today + 40 * D, today + 70 * D, never, status="Pending")  # unpaid: not counted
    return {"active": active, "soon": soon, "renewed": renewed, "frozen": frozen,
            "lapsed": lapsed, "never": never, "later": later}  # fmt: skip


def _ids(data) -> set[int]:
    return {row["id"] for row in data["rows"]}


def test_states_and_counts(people, today):
    p = {k: u.pk for k, u in people.items()}
    found = {s: _ids(directory.page(directory.Query(state=s, size=100), today))
             for s in directory.STATES}  # fmt: skip
    assert found["active"] == {p["active"], p["soon"], p["renewed"]}
    assert found["expiring"] == {p["soon"]}  # the renewed one is not about to lapse
    assert found["frozen"] == {p["frozen"]}
    assert found["expired"] == {p["lapsed"]}
    assert found["none"] == {p["never"], p["later"]}
    assert found["all"] == set(p.values())
    counts = directory.counts(today)
    assert counts == {s: len(ids) for s, ids in found.items()}


def test_row_fields(people, today):
    rows = {r["id"]: r for r in directory.page(directory.Query(size=100), today)["rows"]}
    soon = rows[people["soon"].pk]
    assert (soon["status"], soon["days_left"], soon["renewed"]) == ("Active", 2, False)
    assert rows[people["renewed"].pk]["renewed"] is True
    assert rows[people["lapsed"].pk]["status"] == "Expired"
    assert rows[people["never"].pk]["status"] == "None"
    assert rows[people["later"].pk]["status"] == "Upcoming"
    assert rows[people["frozen"].pk]["status"] == "Frozen"


def test_search_needs_every_word(make_user, today):
    a, b = make_user(), make_user()
    a.first_name, a.last_name = "Ayşe", "Kaya"
    b.first_name, b.last_name = "Ayşe", "Demir"
    a.save()
    b.save()
    assert _ids(directory.page(directory.Query(q="ayşe kaya"), today)) == {a.pk}
    assert _ids(directory.page(directory.Query(q="AYŞE"), today)) >= {a.pk, b.pk}


def test_sort_and_paging(make_user, make_sub, today):
    users = [make_user() for _ in range(3)]
    for n, u in enumerate(users):
        make_sub(today - D, today + (10 + n) * D, u)
    query = directory.Query(state="active", sort="ends", desc=True, size=25)
    assert [r["id"] for r in directory.page(query, today)["rows"]] == [u.pk for u in users[::-1]]
    many = directory.page(directory.Query(state="active", page=99, size=25), today)
    assert many["page"] == many["pages"] == 1  # a page past the end shows the last one


def test_parse_falls_back_to_defaults():
    q = directory.parse({"state": "bogus", "sort": "email", "page": "x", "size": "7"}, "a")
    assert (q.state, q.sort, q.page, q.size, q.desc) == ("all", "name", 1, 25, False)


def test_members_json(desk, people):
    client, _ = desk
    data = json.loads(get(client, reverse("staff_members_data"), data={"state": "frozen"}).content)
    assert [r["email"] for r in data["rows"]] == [people["frozen"].email]
    assert data["counts"]["frozen"] == 1 and data["total"] == 1
    assert "password" not in str(data)
    bad = get(client, reverse("staff_members_data"), data={"q": "a\x00b"})
    assert bad.status_code == 400 and "error" in json.loads(bad.content)


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.MEMBER])
def test_members_json_is_staff_only(client_for, role):
    client, _ = client_for(role)
    assert get(client, reverse("staff_members_data")).status_code == 403


def test_members_page_renders_without_javascript(desk, people):
    client, _ = desk
    body = get(client, reverse("staff_members"), data={"state": "expiring"}).content.decode()
    assert people["soon"].email in body and people["active"].email not in body
    assert 'data-island="members-grid"' in body and 'id="members-data"' in body
    assert 'aria-current="page"' in body


def test_member_page_summary(desk, people):
    client, _ = desk
    body = get(client, reverse("staff_member", args=[people["soon"].pk])).content.decode()
    assert "2 days left" in body and "Membership periods" in body


def test_checkin_search_lists_matches_with_status(desk, people):
    client, _ = desk
    url = reverse("staff_checkin")
    page = get(client, url, data={"q": people["frozen"].email}).content.decode()
    assert "Check in Mem" in page and ">Frozen<" in page
    part = get(client, url, data={"q": people["frozen"].email}, HTTP_HX_REQUEST="true")
    assert "<html" not in part.content.decode() and "Frozen" in part.content.decode()
    assert "HX-Request" in part["Vary"]


def test_checkin_shows_decision_once(desk, people):
    client, _ = desk
    url = reverse("staff_checkin")
    response = post(client, url, {"member_email": people["frozen"].email}, follow=True)
    body = response.content.decode()
    assert "decision-no" in body and "Membership frozen" in body and "Unfreeze it" in body
    assert "decision-" not in get(client, url).content.decode()  # shown once (PRG)
