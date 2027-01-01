"""PostgreSQL rejects inconsistent rooms and check-ins (docs/02 §1). Raw SQL on purpose."""

import pytest
from django.db import IntegrityError, connection

from apps.accounts.models import RoleName
from tests.accounts._db import rejected, savepoint

from ._db import scan

pytestmark = pytest.mark.django_db

IN = "2026-03-01 08:00:00+00"


def room(**values) -> int:
    values.setdefault("room_name", "Studio A")
    values.setdefault("max_capacity", 20)
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with connection.cursor() as cur:
        cur.execute(
            f"INSERT INTO rooms_facilities ({cols}) VALUES ({marks}) RETURNING room_id",  # noqa: S608
            list(values.values()),
        )
        return cur.fetchone()[0]


def test_room_defaults_to_open():
    room_id = room(floor_zone="1F", equipment_summary="Mats, bikes")
    with connection.cursor() as cur:
        cur.execute("SELECT status FROM rooms_facilities WHERE room_id = %s", [room_id])
        assert cur.fetchone() == ("Open",)


@pytest.mark.parametrize("status", ["Open", "Maintenance", "Closed"])
def test_room_statuses(status):
    room(status=status)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"max_capacity": 0}, "rooms_max_capacity_positive"),
        ({"max_capacity": -1}, "rooms_max_capacity_positive"),
        ({"status": "Broken"}, "rooms_status_valid"),
        ({"status": "open"}, "rooms_status_valid"),
    ],
)
def test_room_checks(values, constraint):
    with rejected(constraint):
        room(**values)


def test_room_name_unique():
    room(room_name="Spin")
    with rejected("room_name"):
        room(room_name="Spin")


def test_valid_checkin_rows(make_user):
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)
    scan(member.pk, checkin_time=IN, checkout_time="2026-03-01 09:30:00+00", calories_estimated=0)
    scan(member.pk, access_method="Reception_Desk", verified_by_id=staff.pk)
    scan(member.pk, access_method="RFID_Card", calories_estimated=450)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"access_method": "Face_ID"}, "checkins_access_method_valid"),
        ({"checkin_time": IN, "checkout_time": IN}, "checkins_checkout_after_checkin"),
        (
            {"checkin_time": IN, "checkout_time": "2026-03-01 07:59:59+00"},
            "checkins_checkout_after_checkin",
        ),
        ({"calories_estimated": -1}, "checkins_calories_non_negative"),
    ],
)
def test_checkin_checks(make_user, values, constraint):
    with rejected(constraint):
        scan(make_user().pk, **values)


def test_deleting_the_verifier_keeps_the_checkin(make_user):
    member, staff = make_user(), make_user(RoleName.RECEPTIONIST)
    scan(member.pk, access_method="Reception_Desk", verified_by_id=staff.pk)
    with connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", [staff.pk])
        cur.execute(
            "SELECT verified_by_id FROM attendance_checkins WHERE member_id = %s", [member.pk]
        )
        assert cur.fetchall() == [(None,)]  # ON DELETE SET NULL


def test_member_with_checkins_cannot_be_deleted(make_user):
    member = make_user()
    scan(member.pk)
    with (
        pytest.raises(IntegrityError, match="attendance_checkins_member_id"),
        savepoint(),
        connection.cursor() as cur,
    ):
        cur.execute("DELETE FROM users WHERE user_id = %s", [member.pk])
