"""Trigger 1 trg_check_class_booking_eligibility (db/sql/trg_check_class_booking_eligibility.sql;
docs/02 §3, docs/04 K14, K35 (3)). Needs fn_lazy_unfreeze in its ordered-lock form
(memberships 0007) and fn_local_now (K15)."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0006_booking_identity_and_fk_actions"),
        ("memberships", "0007_fn_lazy_ordered_locks"),
    ]

    operations = [
        run_sql_file(
            "trg_check_class_booking_eligibility.sql",
            reverse_sql=[
                "DROP TRIGGER trg_check_class_booking_eligibility ON class_bookings",
                "DROP FUNCTION fn_check_class_booking_eligibility()",
            ],
        ),
    ]
