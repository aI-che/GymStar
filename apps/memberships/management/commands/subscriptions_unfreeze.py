"""Daily: Frozen subscriptions whose real end has come → Active (docs/04 K11, docs/02 §3).

The same fn_lazy_unfreeze() that Trigger 1/3 call lazily, for every member, so reports
(View 1 active plans) are right even for members who never check in. Audited like any
management command: audit_cli_execution() + audited_atomic() (docs/01 §8).
"""

from django.core.management.base import BaseCommand

from apps.audit.transactions import audit_cli_execution
from apps.memberships.services import lazy_unfreeze


class Command(BaseCommand):
    help = "Unfreeze every subscription whose freeze has ended (cron, daily)."

    def handle(self, *args, **options) -> None:
        with audit_cli_execution():
            changed = lazy_unfreeze(None)
        self.stdout.write(f"{changed} subscription(s) unfrozen.")
