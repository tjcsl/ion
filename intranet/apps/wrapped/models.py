from django.conf import settings
from django.db import models


class WrappedSnapshotQuerySet(models.QuerySet):
    def for_displayed_year(self) -> "WrappedSnapshotQuerySet":
        """Return the snapshots of the school year that Ion Wrapped currently shows.

        This is ``settings.ION_WRAPPED_YEAR``, or the newest year with snapshots if that is None.
        """
        year = settings.ION_WRAPPED_YEAR or self.aggregate(newest=models.Max("school_year"))["newest"]
        return self.filter(school_year=year)


class WrappedSnapshot(models.Model):
    """One user's precomputed Ion Wrapped statistics for one school year.

    Rows are written only by the ``build_wrapped_snapshots`` command. ``data`` holds raw numbers and
    names, with durations in seconds; see ``snapshots.py`` for its layout. Anything under a
    ``private`` key may be shown to the user but must never appear on something they can share.
    """

    #: Increase this whenever the layout of ``data`` changes.
    SCHEMA_VERSION = 1

    objects = WrappedSnapshotQuerySet.as_manager()

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    school_year = models.CharField(max_length=9, help_text='For example, "2025-2026".')
    schema_version = models.PositiveSmallIntegerField(default=SCHEMA_VERSION)
    data = models.JSONField()
    # Not auto_now: bulk_create() does not apply it when it updates existing rows.
    generated_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "school_year"], name="unique_wrapped_snapshot_per_year")]

    def __str__(self):
        return f"{self.user} ({self.school_year})"
