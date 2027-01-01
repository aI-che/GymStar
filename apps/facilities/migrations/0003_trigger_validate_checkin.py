"""Trigger 3 trg_validate_checkin_membership (db/sql/trg_validate_checkin_membership.sql;
docs/02 §3, docs/04 K17, K33). Needs fn_lazy_unfreeze, fn_lazy_expire, fn_local_today."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("facilities", "0002_identity_and_fk_actions"),
        ("memberships", "0005_fn_lazy_expire"),
    ]

    operations = [
        run_sql_file(
            "trg_validate_checkin_membership.sql",
            reverse_sql=[
                "DROP TRIGGER trg_validate_checkin_membership ON attendance_checkins",
                "DROP FUNCTION fn_validate_checkin_membership()",
            ],
        ),
    ]
