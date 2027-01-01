"""Trigger 4 trg_activate_sub_on_payment (db/sql/trg_activate_sub_on_payment.sql)."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0002_identity_fk_actions_composite_fk"),
    ]

    operations = [
        run_sql_file(
            "trg_activate_sub_on_payment.sql",
            reverse_sql=[
                "DROP TRIGGER trg_activate_sub_on_payment ON payments_and_pos",
                "DROP FUNCTION fn_activate_sub_on_payment()",
            ],
        ),
    ]
