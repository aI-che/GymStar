"""Raw check-in INSERT for the facilities tests."""

from django.db import connection


def scan(member_id: int | None, **values) -> str:
    """Raw INSERT of one check-in (QR_Pass unless given); returns what Trigger 3 decided."""
    values = {"member_id": member_id, "access_method": "QR_Pass", **values}
    cols = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with connection.cursor() as cur:
        cur.execute(
            f"INSERT INTO attendance_checkins ({cols}) VALUES ({marks})"  # noqa: S608
            " RETURNING checkin_status",
            list(values.values()),
        )
        return cur.fetchone()[0]
