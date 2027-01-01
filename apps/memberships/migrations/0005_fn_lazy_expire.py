"""fn_lazy_expire(bigint) (db/sql/fn_lazy_expire.sql; docs/04 K32 (5))."""

from django.db import migrations

from apps.core.db import run_sql_file


class Migration(migrations.Migration):
    dependencies = [
        ("memberships", "0004_fn_to_local"),
    ]

    operations = [
        run_sql_file("fn_lazy_expire.sql", reverse_sql="DROP FUNCTION fn_lazy_expire(bigint)"),
    ]
