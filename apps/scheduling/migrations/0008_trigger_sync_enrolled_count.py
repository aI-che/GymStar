"""Trigger 2 trg_sync_class_enrolled_count (db/sql/trg_sync_class_enrolled_count.sql;
docs/02 §3, docs/03 D2, docs/04 K14, K35 (4))."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0007_trigger_booking_eligibility"),
    ]

    operations = [
        run_sql_file(
            "trg_sync_class_enrolled_count.sql",
            reverse_sql=[
                "DROP TRIGGER trg_sync_class_enrolled_count ON class_bookings",
                "DROP FUNCTION fn_sync_class_enrolled_count()",
            ],
        ),
    ]
