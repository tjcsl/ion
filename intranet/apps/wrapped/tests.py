from django.contrib import admin
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from ...test.ion_test import IonTestCase
from ..users.models import User
from .models import WrappedSnapshot


class WrappedSnapshotModelTest(IonTestCase):
    def make_snapshot(self, user, school_year):
        return WrappedSnapshot.objects.create(user=user, school_year=school_year, data={}, generated_at=timezone.now())

    def test_one_snapshot_per_user_and_year(self):
        user = User.objects.create(username="2026student")
        self.make_snapshot(user, "2024-2025")
        self.make_snapshot(user, "2025-2026")

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_snapshot(user, "2025-2026")

        # Snapshots go away with their user.
        user.delete()
        self.assertEqual(0, WrappedSnapshot.objects.count())

    def test_displayed_year(self):
        # Nothing has been built yet.
        self.assertFalse(WrappedSnapshot.objects.for_displayed_year().exists())

        user = User.objects.create(username="2026student")
        old = self.make_snapshot(user, "2024-2025")
        new = self.make_snapshot(user, "2025-2026")

        # By default, the newest year with snapshots is displayed.
        self.assertEqual([new], list(WrappedSnapshot.objects.for_displayed_year()))

        with override_settings(ION_WRAPPED_YEAR="2024-2025"):
            self.assertEqual([old], list(WrappedSnapshot.objects.for_displayed_year()))

        # A configured year without snapshots does not fall back to a different one.
        with override_settings(ION_WRAPPED_YEAR="2020-2021"):
            self.assertFalse(WrappedSnapshot.objects.for_displayed_year().exists())

    def test_not_in_django_admin(self):
        self.assertFalse(admin.site.is_registered(WrappedSnapshot))
