"""View 3 vw_member_pr_and_volume (docs/02 View 3, docs/11 TXN-UC-03, K36 (3))."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection

from apps.training.models import MemberPrAndVolume

pytestmark = pytest.mark.django_db

D = timedelta(days=1)
COLUMNS = (
    "exercise_name, target_muscle_group, personal_record_kg, estimated_1rm_kg,"
    " total_volume_kg, muscle_group_volume_kg, log_count, last_performed_date"
)


def _view(member_id: int, exercise_id: int) -> tuple | None:
    with connection.cursor() as cur:
        cur.execute(
            f"SELECT {COLUMNS} FROM vw_member_pr_and_volume"  # noqa: S608
            " WHERE member_id = %s AND exercise_id = %s",
            [member_id, exercise_id],
        )
        return cur.fetchone()


def test_pdf_example_105_kg_times_8(make_log, make_exercise, member, today):
    """TXN-UC-03: PR 105.0 kg, Epley 1RM 105 × (1 + 8/30) = 133.0, rounded to 2 places."""
    bench = make_exercise("Chest", exercise_name="Bench Press")
    make_log(exercise_id=bench, sets_completed=1, reps_completed=8, weight_kg=Decimal("105.0"))
    assert _view(member.pk, bench) == (
        "Bench Press", "Chest", Decimal("105.00"), Decimal("133.00"), Decimal("840.00"),
        Decimal("840.00"), 1, today,
    )  # fmt: skip


def test_pr_and_1rm_come_from_different_rows(make_log, make_exercise, member, today):
    """PR = heaviest weight; 1RM = the best Epley estimate (a lighter set can win)."""
    lift = make_exercise()
    make_log(exercise_id=lift, reps_completed=1, weight_kg=Decimal("120"), performed_date=today - D)
    make_log(exercise_id=lift, reps_completed=12, weight_kg=Decimal("100"), performed_date=today)
    pr, one_rm = _view(member.pk, lift)[2:4]  # type: ignore[index]
    assert pr == Decimal("120.00")
    assert one_rm == Decimal("140.00")  # 100 × 1.4 beats 120 × (1 + 1/30) = 124.00


def test_volume_count_and_last_date(make_log, make_exercise, member, today):
    lift = make_exercise()
    make_log(exercise_id=lift, sets_completed=3, reps_completed=10, weight_kg=Decimal("50"),
             performed_date=today - 3 * D)  # fmt: skip
    make_log(exercise_id=lift, sets_completed=2, reps_completed=5, weight_kg=Decimal("60.5"),
             performed_date=today - D)  # fmt: skip
    row = _view(member.pk, lift)
    assert row is not None
    assert row[4] == Decimal("2105.00")  # 3·10·50 + 2·5·60.5
    assert row[6:] == (2, today - D)


def test_muscle_group_volume_is_per_member_and_group(make_log, make_exercise, member, make_user):
    a, b, legs = make_exercise("Chest"), make_exercise("Chest"), make_exercise("Legs")
    other = make_user()
    make_log(exercise_id=a, sets_completed=1, reps_completed=10, weight_kg=Decimal("10"))
    make_log(exercise_id=b, sets_completed=1, reps_completed=10, weight_kg=Decimal("20"))
    make_log(exercise_id=legs, sets_completed=1, reps_completed=10, weight_kg=Decimal("100"))
    make_log(member_id=other.pk, exercise_id=a, sets_completed=1, reps_completed=10,
             weight_kg=Decimal("1000"))  # fmt: skip
    assert [_view(member.pk, e)[4:6] for e in (a, b, legs)] == [  # type: ignore[index]
        (Decimal("100.00"), Decimal("300.00")),
        (Decimal("200.00"), Decimal("300.00")),
        (Decimal("1000.00"), Decimal("1000.00")),
    ]
    assert _view(other.pk, a)[4:6] == (Decimal("10000.00"), Decimal("10000.00"))  # type: ignore[index]


def test_largest_values_do_not_overflow(make_log, make_exercise, member):
    """K36 (3): sets::int — SMALLINT × SMALLINT would overflow and break the view."""
    lift = make_exercise()
    make_log(exercise_id=lift, sets_completed=32767, reps_completed=32767,
             weight_kg=Decimal("9999.99"))  # fmt: skip
    assert _view(member.pk, lift)[4] == Decimal(32767 * 32767) * Decimal("9999.99")  # type: ignore[index]


def test_members_without_logs_have_no_rows(member, make_exercise):
    assert _view(member.pk, make_exercise()) is None


def test_read_through_the_unmanaged_model(make_log, make_exercise, member):
    lift = make_exercise("Back", exercise_name="Row")
    make_log(exercise_id=lift, sets_completed=1, reps_completed=8, weight_kg=Decimal("105"))
    row = MemberPrAndVolume.objects.get(member_id=member.pk, exercise_id=lift)
    assert (row.exercise_name, row.personal_record_kg, row.estimated_1rm_kg, row.log_count) == (
        "Row", Decimal("105.00"), Decimal("133.00"), 1,
    )  # fmt: skip


def test_log_count_counts_rows_not_days(make_log, make_exercise, member, today):
    """T2: two sets logged on the same day are two logs."""
    lift = make_exercise()
    make_log(exercise_id=lift, performed_date=today)
    make_log(exercise_id=lift, performed_date=today)
    make_log(exercise_id=lift, performed_date=today - D)
    assert _view(member.pk, lift)[6:] == (3, today)  # type: ignore[index]


def test_muscle_group_volume_counts_sets(make_log, make_exercise, member):
    """T2: the group volume is Σ sets × reps × weight, like total_volume_kg."""
    a, b = make_exercise("Back"), make_exercise("Back")
    make_log(exercise_id=a, sets_completed=3, reps_completed=10, weight_kg=Decimal("20"))
    make_log(exercise_id=b, sets_completed=4, reps_completed=5, weight_kg=Decimal("30.5"))
    assert [_view(member.pk, e)[4:6] for e in (a, b)] == [  # type: ignore[index]
        (Decimal("600.00"), Decimal("1210.00")),
        (Decimal("610.00"), Decimal("1210.00")),
    ]
