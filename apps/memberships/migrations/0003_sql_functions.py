"""K15 local date/time helpers and the K11 lazy-unfreeze function (db/sql/*.sql)."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("memberships", "0002_identity_and_fk_actions"),
    ]

    operations = [
        run_sql_file(
            "fn_local_time.sql",
            reverse_sql=[
                "DROP FUNCTION fn_local_now()",
                "DROP FUNCTION fn_local_today()",
            ],
        ),
        run_sql_file("fn_lazy_unfreeze.sql", reverse_sql="DROP FUNCTION fn_lazy_unfreeze(bigint)"),
    ]
