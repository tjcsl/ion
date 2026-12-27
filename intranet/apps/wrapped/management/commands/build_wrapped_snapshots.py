from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from intranet.apps.wrapped.models import WrappedSnapshot
from intranet.apps.wrapped.snapshots import SchoolYear, build_snapshot_data


class Command(BaseCommand):
    help = "Build the Ion Wrapped snapshots of a school year. Existing snapshots are updated, so this can be run again."

    def add_arguments(self, parser):
        parser.add_argument("--year", required=True, help='The school year, such as "2025-2026".')
        parser.add_argument("--user", help="Only write the snapshot of the user with this username. Ranks still include everyone.")
        parser.add_argument("--skip-logs", action="store_true", help="Do not read the request log. Usage data from an earlier run is kept.")
        parser.add_argument("--dry-run", action="store_true", help="Compute everything, but do not write anything.")
        parser.add_argument("--batch-size", type=int, default=500, help="How many snapshots to write per query (default: %(default)s).")

    def handle(self, *args, **options):
        try:
            year = SchoolYear.parse(options["year"])
        except ValueError as e:
            raise CommandError(str(e)) from e
        if options["batch_size"] < 1:
            raise CommandError("--batch-size must be at least 1.")

        user_id = None
        if options["user"] is not None:
            user_id = get_user_model().objects.filter(username=options["user"]).values_list("id", flat=True).first()
            if user_id is None:
                raise CommandError(f'There is no user named "{options["user"]}".')

        self.stdout.write(f"Computing Ion Wrapped {year}...")
        data = build_snapshot_data(year, include_usage=not options["skip_logs"])
        if not data:
            raise CommandError(f"There are no 8th period signups in {year}.")
        self.stdout.write(f"Computed the statistics of {len(data)} users.")

        if user_id is not None:
            if user_id not in data:
                raise CommandError(f"{options['user']} has no 8th period signups in {year}.")
            data = {user_id: data[user_id]}

        if options["dry_run"]:
            self.stdout.write(f"Dry run: not writing {len(data)} snapshots.")
            return

        # All or nothing, because the ranks of different users belong together.
        with transaction.atomic():
            if options["skip_logs"]:
                self.keep_usage(year, data)
            self.write(year, data, options["batch_size"])
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(data)} snapshots."))

    def keep_usage(self, year, data):
        """Copy the usage section, including its rank, from the existing snapshots."""
        existing = WrappedSnapshot.objects.nocache().filter(school_year=str(year), user_id__in=data)
        for user_id, usage in existing.values_list("user_id", "data__usage"):
            data[user_id]["usage"] = usage

    def write(self, year, data, batch_size):
        now = timezone.now()
        WrappedSnapshot.objects.bulk_create(
            (
                WrappedSnapshot(
                    user_id=user_id, school_year=str(year), schema_version=WrappedSnapshot.SCHEMA_VERSION, data=user_data, generated_at=now
                )
                for user_id, user_data in data.items()
            ),
            batch_size=batch_size,
            update_conflicts=True,
            unique_fields=["user", "school_year"],
            update_fields=["schema_version", "data", "generated_at"],
        )
