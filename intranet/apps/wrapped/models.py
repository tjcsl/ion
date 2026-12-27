from django.conf import settings
from django.db import models


class WrappedSnapshotQuerySet(models.QuerySet):
    def for_displayed_year(self) -> "WrappedSnapshotQuerySet":
        """Return the snapshots of ``settings.ION_WRAPPED_YEAR``, or of the newest year if that is None."""
        year = settings.ION_WRAPPED_YEAR or self.aggregate(newest=models.Max("school_year"))["newest"]
        return self.filter(school_year=year)


class WrappedSnapshot(models.Model):
    """One user's Ion Wrapped statistics for one school year, written by the ``build_wrapped_snapshots`` command.

    Anything under a ``private`` key in ``data`` must never appear on something that can be shared.
    """

    # Increase this whenever the layout of data changes.
    SCHEMA_VERSION = 1

    objects = WrappedSnapshotQuerySet.as_manager()

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    school_year = models.CharField(max_length=9, help_text='For example, "2025-2026".')
    schema_version = models.PositiveSmallIntegerField(default=SCHEMA_VERSION)
    data = models.JSONField()
    # Not auto_now, because bulk_create() does not apply it when it updates rows.
    generated_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "school_year"], name="unique_wrapped_snapshot_per_year")]

    def __str__(self):
        return f"{self.user} ({self.school_year})"
