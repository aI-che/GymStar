"""View 1 vw_admin_monthly_revenue (db/sql/vw_admin_monthly_revenue.sql) and its read-only
managed=False model. Needs fn_to_local() from memberships 0004 (docs/04 K31)."""

from django.db import migrations, models

from apps.core.db import run_sql_file


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0003_trigger_activate_sub'),
        ('memberships', '0004_fn_to_local'),
    ]

    operations = [
        run_sql_file(
            "vw_admin_monthly_revenue.sql", reverse_sql="DROP VIEW vw_admin_monthly_revenue"
        ),
        migrations.CreateModel(
            name='MonthlyRevenue',
            fields=[
                ('pk', models.CompositePrimaryKey('revenue_month', 'transaction_type', 'payment_method', blank=True, editable=False, primary_key=True, serialize=False)),
                ('revenue_month', models.DateField()),
                ('transaction_type', models.CharField(choices=[('Membership', 'Membership'), ('POS_Sale', 'Pos Sale'), ('PT_Package', 'Pt Package')], max_length=12)),
                ('payment_method', models.CharField(choices=[('Credit_Card', 'Credit Card'), ('Cash', 'Cash'), ('Transfer', 'Transfer')], max_length=12)),
                ('transaction_count', models.BigIntegerField()),
                ('total_amount', models.DecimalField(decimal_places=2, max_digits=20)),
                ('active_plan_count', models.BigIntegerField()),
            ],
            options={
                'db_table': 'vw_admin_monthly_revenue',
                'managed': False,
            },
        ),
    ]
