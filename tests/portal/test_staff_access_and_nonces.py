"""Inherited permissions, staff route access and independent form nonces across tabs."""

import re
from typing import Any, cast

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.accounts.guards import PUBLIC, ROLES
from apps.accounts.models import RoleName
from apps.accounts.rbac import effective
from apps.portal.forms import NONCE_KEEP, consume_nonce, issue_nonce
from apps.training.models import Exercise
from tests.accounts.test_rbac import _parse_docs
from tests.portal.conftest import get, post

# docs/09 shows the inherited grants


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER])
def test_docs_09_states_the_effective_grant_of_upper_roles(role):
    documented = _parse_docs()
    for table, cells in documented.items():
        assert set(cells[role]) == set(effective(role, table)), table


# staff routes belong to staff

# A trainer maintains the exercise catalog (docs/09 exercises: Trainer CRU, no D).
TRAINER_STAFF_ROUTES = {"staff/exercises/", "staff/exercises/new/",
                        "staff/exercises/<int:exercise_id>/",
                        "staff/exercises/<int:exercise_id>/edit/"}  # fmt: skip


def _routes(resolver: URLResolver, prefix: str = ""):
    for p in cast(list[Any], resolver.url_patterns):
        if isinstance(p, URLResolver):
            yield from _routes(p, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p.callback


def _admits(marker: Any, role: str) -> bool:
    if marker == PUBLIC:
        return True
    if marker[0] == ROLES:
        return role in marker[1]
    return marker[1] in effective(role, marker[0])


STAFF_ROUTES = [(path, cb) for path, cb in _routes(get_resolver()) if path.startswith("staff/")]


def test_there_are_staff_routes():
    assert len(STAFF_ROUTES) > 20


@pytest.mark.parametrize(("path", "view"), STAFF_ROUTES, ids=lambda v: str(v))
def test_staff_routes_are_closed_to_members_and_mostly_to_trainers(path, view):
    marker = view.rbac
    assert not _admits(marker, RoleName.MEMBER), path
    assert _admits(marker, RoleName.TRAINER) is (path in TRAINER_STAFF_ROUTES), path


pytestmark_db = pytest.mark.django_db(databases=["default", "audit_log"])


@pytestmark_db
def test_member_cannot_open_the_staff_plan_list(client_for):
    client, _ = client_for(RoleName.MEMBER)
    assert get(client, reverse("staff_plans")).status_code == 403


@pytestmark_db
@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST])
def test_staff_still_open_the_plan_list(client_for, role):
    client, _ = client_for(role)
    assert get(client, reverse("staff_plans")).status_code == 200


@pytestmark_db
def test_trainer_adds_an_exercise_and_lands_on_it(client_for):
    """2026-12-21 (docs/15 U2): a saved exercise opens its own page (it was the list)."""
    client, _ = client_for(RoleName.TRAINER)
    menu = get(client, reverse("trainer_home")).content.decode()
    assert reverse("staff_exercises") in menu
    response = post(client, reverse("staff_exercise_new"),
                    {"exercise_name": "Trainer Row", "target_muscle_group": "Back"},
                    follow=True)  # fmt: skip
    assert response.status_code == 200
    body = response.content.decode()
    assert "<h1" in body and "Trainer Row" in body and ">Edit</a>" in body
    assert "Delete</button>" not in body  # no D for a trainer
    library = get(client, reverse("staff_exercises")).content.decode()
    assert reverse("staff_exercise_new") in library


@pytestmark_db
def test_receptionist_exercise_list_is_read_only(client_for):
    client, _ = client_for(RoleName.RECEPTIONIST)
    body = get(client, reverse("staff_exercises")).content.decode()
    assert reverse("staff_exercise_new") not in body
    ex = Exercise.objects.create(exercise_name="Desk Row", target_muscle_group="Lats")
    page = get(client, reverse("staff_exercise", args=[ex.pk])).content.decode()
    assert "Desk Row" in page and "Delete</button>" not in page and ">Edit</a>" not in page


@pytestmark_db
def test_manager_exercise_list_can_delete(client_for):
    client, _ = client_for(RoleName.MANAGER)
    post(client, reverse("staff_exercise_new"),
         {"exercise_name": "Manager Row", "target_muscle_group": "Back"})  # fmt: skip
    body = get(client, reverse("staff_exercises")).content.decode()
    assert reverse("staff_exercise_new") in body
    ex = Exercise.objects.get(exercise_name="Manager Row")
    page = get(client, reverse("staff_exercise", args=[ex.pk])).content.decode()
    assert "Delete</button>" in page and ">Edit</a>" in page


# one nonce per form, several tabs


def _request(session_key: str | None = None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(session=SessionStore(session_key))


def _issued(times: int, key: str = "k") -> tuple[str, list[str]]:
    """`times` page loads of one form in one browser session (each saved, like real tabs)."""
    first = _request()
    first.session.save()
    session_key = cast(str, first.session.session_key)
    values = []
    for _ in range(times):
        tab = _request(session_key)
        values.append(issue_nonce(tab, key))
        tab.session.save()
    return session_key, values


@pytestmark_db
def test_two_tabs_each_submit_once():
    session_key, (a, b) = _issued(2)
    assert consume_nonce(_request(session_key), "k", b) is True
    assert consume_nonce(_request(session_key), "k", a) is True
    assert consume_nonce(_request(session_key), "k", a) is False


@pytestmark_db
def test_only_the_newest_nonces_are_kept():
    session_key, values = _issued(NONCE_KEEP + 1)
    assert consume_nonce(_request(session_key), "k", values[0]) is False


@pytestmark_db
def test_the_newest_nonces_all_work():
    session_key, values = _issued(NONCE_KEEP + 1)
    for value in values[1:]:
        assert consume_nonce(_request(session_key), "k", value) is True


@pytestmark_db
def test_the_end_of_request_save_keeps_the_other_tabs_nonces():
    """The consuming request saves its own session copy at the end; it must not drop the rest."""
    session_key, (a, b) = _issued(2)
    request = _request(session_key)
    assert consume_nonce(request, "k", a) is True
    request.session.save()  # what SessionMiddleware does after the view
    assert consume_nonce(_request(session_key), "k", b) is True


def _form_nonce(body: str, action: str) -> str:
    start = body.index(f'action="{action}"')
    match = re.search(r'name="form_nonce" value="([^"]+)"', body[start:])
    assert match
    return match.group(1)


@pytest.fixture
def desk_page(client_for, make_sub, make_plan, today):
    from datetime import timedelta

    client, _ = client_for(RoleName.RECEPTIONIST)
    member = make_sub(today - timedelta(days=1), today + timedelta(days=30)).member
    return client, member, make_plan(price="90.00")


def _page(client, member) -> str:
    return get(client, reverse("staff_member", args=[member.pk])).content.decode()


def _payments(member) -> int:
    from apps.billing.models import Payment

    return Payment.objects.filter(member=member).count()


@pytestmark_db
def test_renew_then_pt_from_one_page_load(desk_page):
    client, member, plan = desk_page
    body = _page(client, member)
    renew, pt = (
        reverse("staff_renew", args=[member.pk]),
        reverse("staff_pt_package", args=[member.pk]),
    )
    post(client, renew, {"plan": plan.pk, "payment_method": "Cash",
                         "form_nonce": _form_nonce(body, renew)})  # fmt: skip
    response = post(client, pt, {"sessions": 2, "amount": "200", "payment_method": "Cash",
                                 "form_nonce": _form_nonce(body, pt)}, follow=True)  # fmt: skip
    assert "2 PT sessions added" in response.content.decode()
    assert _payments(member) == 2


@pytestmark_db
def test_an_older_tab_still_sells(desk_page):
    client, member, _ = desk_page
    pt = reverse("staff_pt_package", args=[member.pk])
    old_tab, new_tab = _page(client, member), _page(client, member)
    for body in (old_tab, new_tab):
        post(client, pt, {"sessions": 1, "amount": "100", "payment_method": "Cash",
                          "form_nonce": _form_nonce(body, pt)})  # fmt: skip
    assert _payments(member) == 2


@pytestmark_db
def test_a_renew_nonce_does_not_open_the_pt_form(desk_page):
    client, member, _ = desk_page
    body = _page(client, member)
    renew, pt = (
        reverse("staff_renew", args=[member.pk]),
        reverse("staff_pt_package", args=[member.pk]),
    )
    response = post(client, pt, {"sessions": 1, "amount": "100", "payment_method": "Cash",
                                 "form_nonce": _form_nonce(body, renew)}, follow=True)  # fmt: skip
    assert "was not processed" in response.content.decode()
    assert _payments(member) == 0
