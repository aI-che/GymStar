"""Daily: Scheduled classes that have ended → Completed (docs/04 K34 (4), U4).

`schedule_date + end_time <= fn_local_now()` (local time, K15): the exact complement of
Trigger 6's "still to come". Bookings are left as they are (K35 G-2). Audited like any
management command (docs/01 §8)."""

from django.core.management.base import BaseCommand

from apps.audit.transactions import audit_cli_execution
from apps.scheduling.services import complete_finished_classes


class Command(BaseCommand):
    help = "Mark every finished Scheduled class as Completed (cron, daily)."

    def handle(self, *args, **options) -> None:
        with audit_cli_execution():
            changed = complete_finished_classes()
        self.stdout.write(f"{changed} class(es) completed.")
