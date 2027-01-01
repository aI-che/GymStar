"""`manage.py import_exercises --json <file> --database-name <NAME>` (docs/10, docs/04 K43 (4)).

Add-only: keeps every exercise already in the table and adds the MIT exercises it lacks;
empty instructions of a matching exercise take the MIT steps. Safe on a seeded database and
safe to run twice. The database name is repeated as a confirmation, as in seed_kaggle_data.
Audited like any management command (docs/01 §8); output holds counts only."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.audit.transactions import audit_cli_execution
from apps.core import seed_kaggle


class Command(BaseCommand):
    help = "Add the MIT exercises (hasaneyldrm/exercises-dataset) that the catalogue lacks."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--json", required=True, help="data/exercises.json (MIT; docs/10).")
        parser.add_argument(
            "--database-name",
            required=True,
            help="Name of the target database, repeated as a confirmation.",
        )

    def handle(self, *args, **options) -> None:
        if options["database_name"] != connection.settings_dict["NAME"]:
            raise CommandError("--database-name does not match the configured database.")
        try:
            with audit_cli_execution():
                result, skipped = seed_kaggle.import_exercises(Path(options["json"]))
        except seed_kaggle.SeedError as exc:
            raise CommandError(str(exc)) from exc
        counts = (f"{k}={result[k]}" for k in ("added", "filled", "already_present"))
        self.stdout.write("exercises: " + ", ".join(counts))
        self.stdout.write(
            "skipped: " + (", ".join(f"{k}={v}" for k, v in sorted(skipped.items())) or "none")
        )
