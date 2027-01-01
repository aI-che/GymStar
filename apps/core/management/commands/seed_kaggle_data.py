"""Card K: `manage.py seed_kaggle_data --data-dir data/kaggle --database-name <NAME>` (docs/10).

Optional `--exercises-json <file>`: the MIT exercises are added to the megaGym ones (K43 (4)).

Dev and test databases only: the target database name must be repeated on the command line,
so the command never writes to a database by accident. Audited like any management command
(docs/01 §8); output holds counts only, never row values."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.audit.transactions import audit_cli_execution
from apps.core import seed_kaggle


class Command(BaseCommand):
    help = "Load the Kaggle CSVs (docs/10) and rule-based sample data into an empty database."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--data-dir", required=True)
        parser.add_argument(
            "--exercises-json",
            help="hasaneyldrm/exercises-dataset data/exercises.json (MIT; docs/10): "
            "its exercises that megaGymDataset.csv lacks are added.",
        )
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
                exercises = options.get("exercises_json")
                loaded, skipped = seed_kaggle.run(
                    Path(options["data_dir"]), Path(exercises) if exercises else None
                )
        except seed_kaggle.SeedError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("loaded: " + ", ".join(f"{k}={v}" for k, v in sorted(loaded.items())))
        self.stdout.write(
            "skipped: " + (", ".join(f"{k}={v}" for k, v in sorted(skipped.items())) or "none")
        )
