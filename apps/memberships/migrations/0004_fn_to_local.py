"""K15 helper fn_to_local(timestamptz) (db/sql/fn_to_local.sql); kept with the other K15
helpers so later apps can use it without depending on billing (docs/04 K31)."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("memberships", "0003_sql_functions"),
    ]

    operations = [
        run_sql_file(
            "fn_to_local.sql", reverse_sql="DROP FUNCTION fn_to_local(timestamp with time zone)"
        ),
    ]
