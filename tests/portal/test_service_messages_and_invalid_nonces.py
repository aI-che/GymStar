"""Service errors have user-facing messages. Non-ASCII nonces invalidate the form key."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.memberships.services import MembershipError
from apps.portal.forms import consume_nonce
from apps.portal.messages import CODE_MESSAGES, explain
from tests.portal.conftest import post
from tests.portal.test_staff_access_and_nonces import _issued, _request

APPS = Path(__file__).resolve().parents[2] / "apps"
_RAISED = re.compile(r'[A-Za-z]+Error\(\s*"([a-z_]+)"')
_CONSTRAINT_CODE = re.compile(r'^\s*"[a-z0-9_]+":\s*"([a-z_]+)",?\s*$', re.M)  # name → code maps


def _service_codes() -> set[str]:
    codes: set[str] = set()
    for path in APPS.rglob("*.py"):
        if {"portal", "migrations"} & set(path.parts):
            continue
        text = path.read_text(encoding="utf-8")
        codes |= set(_RAISED.findall(text)) | set(_CONSTRAINT_CODE.findall(text))
    return codes


# every service code has people-facing text


def test_the_scan_finds_the_service_codes():
    assert {
        "period_conflict",
        "invalid_duration",
        "already_frozen",
        "email_taken",
    } <= _service_codes()


def test_every_service_code_has_people_facing_text():
    assert sorted(_service_codes() - CODE_MESSAGES.keys()) == []


@pytest.mark.parametrize("code", ["period_conflict", "invalid_duration"])
def test_freeze_refusals_are_explained(code):
    raw = "raw service text"
    assert explain(MembershipError(code, raw)) not in ("", raw)


def test_period_conflict_text_suits_member_and_desk():
    text = explain(MembershipError("period_conflict", ""))
    assert "member's" not in text and "next membership period" in text


# a non-ASCII nonce is a wrong nonce

pytestmark_db = pytest.mark.django_db(databases=["default", "audit_log"])


@pytestmark_db
@pytest.mark.parametrize("posted", ["ç" * 22, "abc-ü-def", "😀"])
def test_a_non_ascii_nonce_is_false_and_burns(posted):
    session_key, (value,) = _issued(1)
    assert consume_nonce(_request(session_key), "k", posted) is False
    assert consume_nonce(_request(session_key), "k", value) is False


@pytestmark_db
def test_desk_answers_a_non_ascii_nonce_without_an_error(client_for, make_sub, today):
    client, _ = client_for(RoleName.RECEPTIONIST)
    member = make_sub(today - timedelta(days=1), today + timedelta(days=30)).member
    client.get(reverse("staff_member", args=[member.pk]))
    response = post(client, reverse("staff_pt_package", args=[member.pk]),
                    {"sessions": 1, "amount": "100", "payment_method": "Cash",
                     "form_nonce": "ünïcode"}, follow=True)  # fmt: skip
    assert response.status_code == 200
    assert "was not processed" in response.content.decode()
