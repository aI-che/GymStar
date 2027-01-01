"""Trigger 5 trg_check_schedule_room_capacity (db/sql/trg_check_schedule_room_capacity.sql;
docs/02 §3, docs/04 S2, K34 (2), (8))."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0002_identity_and_fk_actions"),
    ]

    operations = [
        run_sql_file(
            "trg_check_schedule_room_capacity.sql",
            reverse_sql=[
                "DROP TRIGGER trg_check_schedule_room_capacity ON class_schedules",
                "DROP FUNCTION fn_check_schedule_room_capacity()",
            ],
        ),
    ]
