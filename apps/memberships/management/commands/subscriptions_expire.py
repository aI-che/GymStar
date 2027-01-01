"""Daily: Active subscriptions past their end_date → Expired (docs/04 K32 (5)).

The same fn_lazy_expire() Trigger 3 calls at check-in, for every member, so members who
never check in are not reported as active (View 1). Audited like any management command."""

from django.core.management.base import BaseCommand

from apps.audit.transactions import audit_cli_execution
from apps.memberships.services import lazy_expire


class Command(BaseCommand):
    help = "Expire every Active subscription whose end date has passed (cron, daily)."

    def handle(self, *args, **options) -> None:
        with audit_cli_execution():
            changed = lazy_expire(None)
        self.stdout.write(f"{changed} subscription(s) expired.")
