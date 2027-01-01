"""check_in() service (docs/04 K33 (3), (6), (7)): one audited INSERT … RETURNING
checkin_status; Rejected_* is a result, not an error."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import RoleName
from apps.core.errors import BusinessError
from apps.facilities.services import CheckinError, CheckinResult, check_in
from apps.memberships.services import MembershipError

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
QR_SQL = (
    "INSERT INTO attendance_checkins (member_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s) RETURNING checkin_status"
)
DESK_SQL = (
    "INSERT INTO attendance_checkins (member_id, verified_by_id, checkin_time, access_method)"
    " VALUES (%s, %s, %s, %s) RETURNING checkin_status"
)


@pytest.fixture
def member(make_sub, today):
    return make_sub(today - 5 * D, today + 25 * D).member


@pytest.fixture
def staff(make_user):
    return make_user(RoleName.RECEPTIONIST)


def _rows(member_id: int) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT access_method, verified_by_id, checkin_status FROM attendance_checkins"
            " WHERE member_id = %s ORDER BY checkin_id",
            [member_id],
        )
        return cur.fetchall()


def _count() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM attendance_checkins")
        return cur.fetchone()[0]


def test_error_types():
    assert issubclass(CheckinError, BusinessError)
    assert issubclass(MembershipError, BusinessError)
    err = CheckinError("member_not_found", "No such member.")
    assert (err.code, str(err)) == ("member_not_found", "No such member.")


@pytest.mark.parametrize("method", ["QR_Pass", "RFID_Card"])
def test_turnstile_scan_is_approved(member, method):
    before = timezone.now()
    assert check_in(member.pk, method) == CheckinResult("Approved", True)
    assert _rows(member.pk) == [(method, None, "Approved")]
    with connection.cursor() as cur:
        cur.execute(
            "SELECT checkin_time FROM attendance_checkins WHERE member_id = %s", [member.pk]
        )
        (at,) = cur.fetchone()
    assert before <= at <= timezone.now()  # the moment of the scan, not the tx start


def test_rejection_is_a_result_and_is_stored(make_sub, today):
    sub = make_sub(today - 30 * D, today - D)
    assert check_in(sub.member_id, "QR_Pass") == CheckinResult("Rejected_Expired", False)
    assert _rows(sub.member_id) == [("QR_Pass", None, "Rejected_Expired")]
    sub.refresh_from_db()
    assert sub.status == "Expired"


@pytest.mark.parametrize("role", [RoleName.OWNER, RoleName.MANAGER, RoleName.RECEPTIONIST])
def test_reception_desk_stores_the_verifier(member, make_user, role):
    verifier = make_user(role)
    assert check_in(member.pk, "Reception_Desk", verifier.pk).approved is True
    assert _rows(member.pk) == [("Reception_Desk", verifier.pk, "Approved")]


@pytest.mark.parametrize("role", [RoleName.TRAINER, RoleName.MEMBER])
def test_verifier_must_be_front_desk_or_management(member, make_user, role):
    with pytest.raises(CheckinError) as info:
        check_in(member.pk, "Reception_Desk", make_user(role).pk)
    assert info.value.code == "staff_not_allowed"
    assert _count() == 0


def test_inactive_or_unknown_verifier(member, staff):
    staff.is_active = False
    staff.save()
    for verifier_id in (staff.pk, staff.pk + 10_000):
        with pytest.raises(CheckinError) as info:
            check_in(member.pk, "Reception_Desk", verifier_id)
        assert info.value.code == "staff_not_allowed"
    assert _count() == 0


def test_two_scans_are_two_rows(member):
    check_in(member.pk, "QR_Pass")
    check_in(member.pk, "QR_Pass")
    assert _rows(member.pk) == [("QR_Pass", None, "Approved")] * 2


def test_exact_templates_and_no_status_sent(member, staff):
    with CaptureQueriesContext(connection) as queries:
        check_in(member.pk, "QR_Pass")
        check_in(member.pk, "Reception_Desk", staff.pk)
    sql = [q["sql"] for q in queries.captured_queries]
    inserts = [s for s in sql if "attendance_checkins" in s]
    assert len(inserts) == 2
    assert "checkin_status)" not in " ".join(inserts)  # never a column of the INSERT
    assert all(s.startswith("INSERT INTO attendance_checkins (member_id, ") for s in inserts)


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ((1, "Face_ID", None), "invalid_access_method"),
        ((1, "qr_pass", None), "invalid_access_method"),
        ((1, "", None), "invalid_access_method"),
        ((2**63, "QR_Pass", None), "member_not_found"),
        ((-(2**63) - 1, "QR_Pass", None), "member_not_found"),
        ((1, "Reception_Desk", None), "verifier_required"),
        ((1, "QR_Pass", 1), "verifier_not_allowed"),
        ((1, "RFID_Card", 1), "verifier_not_allowed"),
        ((1, "Reception_Desk", 2**63), "staff_not_allowed"),
        ((2**63, "Face_ID", None), "invalid_access_method"),  # method first
        ((2**63, "Reception_Desk", None), "member_not_found"),  # range before verifier
    ],
)
def test_out_of_domain_input_is_refused_without_a_query(args, code):
    with CaptureQueriesContext(connection) as queries, pytest.raises(CheckinError) as info:
        check_in(*args)
    assert info.value.code == code
    assert queries.captured_queries == []


@pytest.mark.parametrize(
    "args",
    [
        ("1", "QR_Pass", None),
        (True, "QR_Pass", None),
        (1.0, "QR_Pass", None),
        (None, "QR_Pass", None),
        (1, None, None),
        (1, 1, None),
        (1, "Reception_Desk", "2"),
        (1, "Reception_Desk", True),
    ],
)
def test_wrong_types_raise_type_error_without_a_query(args):
    with CaptureQueriesContext(connection) as queries, pytest.raises(TypeError):
        check_in(*args)
    assert queries.captured_queries == []


def test_desk_check_in_needs_one_staff_query_then_the_insert(member, staff):
    with CaptureQueriesContext(connection) as queries:
        check_in(member.pk, "Reception_Desk", staff.pk)
    business = [
        q["sql"]
        for q in queries.captured_queries
        if "users" in q["sql"] or "attendance_checkins" in q["sql"]
    ]
    assert len(business) == 2
    assert "FROM users" in business[0]
    assert business[1].startswith("INSERT INTO attendance_checkins")
