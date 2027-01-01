"""Trigger 6 trg_check_room_capacity_reduction (db/sql/trg_check_room_capacity_reduction.sql;
docs/02 §3, docs/04 K34 (1)). Needs fn_local_now (K15)."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("scheduling", "0003_trigger_schedule_room_capacity"),
        ("memberships", "0003_sql_functions"),
    ]

    operations = [
        run_sql_file(
            "trg_check_room_capacity_reduction.sql",
            reverse_sql=[
                "DROP TRIGGER trg_check_room_capacity_reduction ON rooms_facilities",
                "DROP FUNCTION fn_check_room_capacity_reduction()",
            ],
        ),
    ]
