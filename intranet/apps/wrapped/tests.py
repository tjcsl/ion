import datetime

from django.contrib import admin
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from ...test.ion_test import IonTestCase
from ...utils.deletion import HISTORICAL_USER_ID
from ..eighth.models import EighthActivity, EighthBlock, EighthRoom, EighthScheduledActivity, EighthSignup, EighthSponsor
from ..users.models import User
from .models import WrappedSnapshot
from .snapshots import SchoolYear, build_eighth_stats

YEAR = SchoolYear.parse("2025-2026")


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


class SchoolYearTest(IonTestCase):
    def test_parse(self):
        self.assertEqual("2025-2026", str(YEAR))
        self.assertEqual((datetime.date(2025, 8, 1), datetime.date(2026, 7, 31)), YEAR.dates)

        for label in ("2025", "2025-2027", "2026-2025", "25-26", "2025-2026 ", "2025/2026", ""):
            with self.subTest(label=label), self.assertRaises(ValueError):
                SchoolYear.parse(label)


class WrappedDataTestCase(IonTestCase):
    """Helpers for creating the data that the statistics are built from."""

    def make_user(self, username="2026student", **kwargs):
        return User.objects.create(username=username, user_type="student", graduation_year=2026, **kwargs)

    def schedule(self, activity, date=datetime.date(2025, 10, 1), letter="A", **kwargs):
        if isinstance(activity, str):
            activity = EighthActivity.objects.get_or_create(name=activity)[0]
        block = EighthBlock.objects.get_or_create(date=date, block_letter=letter)[0]
        return EighthScheduledActivity.objects.create(block=block, activity=activity, **kwargs)

    def sign_up(self, user, scheduled_activity, **kwargs):
        return EighthSignup.objects.create(user=user, scheduled_activity=scheduled_activity, **kwargs)


class EighthStatsTest(WrappedDataTestCase):
    def test_no_signups(self):
        self.make_user()
        self.assertEqual({}, build_eighth_stats(YEAR))

    def test_counts(self):
        user = self.make_user()
        chess = EighthActivity.objects.create(name="Chess")
        go = EighthActivity.objects.create(name="Board games: Go")
        for day in (1, 8, 15):
            self.sign_up(user, self.schedule(chess, datetime.date(2025, 10, day)), after_deadline=day == 1)
        self.sign_up(user, self.schedule(go, datetime.date(2025, 10, 1), "B"))

        # Somebody else's signups do not get mixed in, and somebody who has left still counts.
        former = User.objects.create(username="2020former", user_type="alum")
        self.sign_up(former, EighthScheduledActivity.objects.get(activity=go))

        stats = build_eighth_stats(YEAR)
        self.assertEqual({user.id, former.id}, set(stats))
        self.assertEqual(1, stats[former.id]["total_signups"])

        stats = stats[user.id]
        self.assertEqual(4, stats["total_signups"])
        self.assertEqual(2, stats["unique_activities"])
        self.assertEqual(1, stats["after_deadline_signups"])
        self.assertEqual([{"name": "Chess", "count": 3}, {"name": "Board games: Go", "count": 1}], stats["top_activities"])
        self.assertEqual([{"name": "A", "count": 3}, {"name": "B", "count": 1}], stats["top_blocks"])

    def test_top_five_with_ties(self):
        user = self.make_user()
        for day, name in enumerate(("Golf", "Fencing", "Email", "Drama", "Chess", "Band"), start=1):
            self.sign_up(user, self.schedule(name, datetime.date(2025, 10, day)))
        self.sign_up(user, self.schedule(EighthActivity.objects.get(name="Golf"), datetime.date(2025, 10, 7)))

        # Golf is on top with two signups. The others are tied, so they are in alphabetical order.
        top = build_eighth_stats(YEAR)[user.id]["top_activities"]
        self.assertEqual(["Golf", "Band", "Chess", "Drama", "Email"], [item["name"] for item in top])

    def test_year_boundaries(self):
        user = self.make_user()
        for date in ((2025, 7, 31), (2025, 8, 1), (2026, 7, 31), (2026, 8, 1)):
            self.sign_up(user, self.schedule(f"Activity {date}", datetime.date(*date)))

        self.assertEqual(2, build_eighth_stats(YEAR)[user.id]["total_signups"])
        self.assertEqual(1, build_eighth_stats(SchoolYear.parse("2024-2025"))[user.id]["total_signups"])

    def test_absences(self):
        user = self.make_user()
        for day, taken, absent, archived in (
            (1, True, True, False),  # Absent
            (2, True, False, True),  # Absent, and archived by the year-end cleanup
            (3, True, True, True),  # Both flags are still only one absence
            (4, True, False, False),  # Present
            (5, False, True, False),  # Attendance was not taken, so Ion does not count this as an absence
            (6, False, False, True),  # The cleanup also archives those
        ):
            scheduled = self.schedule("Chess", datetime.date(2025, 10, day), attendance_taken=taken)
            self.sign_up(user, scheduled, was_absent=absent, archived_was_absent=archived)

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual({"absences": 3}, stats["private"])

        # Archiving the remaining absences does not change the count.
        for signup in EighthSignup.objects.filter(was_absent=True):
            signup.archive_remove_absence()
        self.assertEqual(stats, build_eighth_stats(YEAR)[user.id])

    def test_rooms_and_sponsors(self):
        user = self.make_user()
        gym, library, lab = (EighthRoom.objects.create(name=name) for name in ("Gym", "Library", "200"))
        ann = EighthSponsor.objects.create(first_name="Ann", last_name="Lewis", show_full_name=True)
        bob = EighthSponsor.objects.create(first_name="Bob", last_name="Lewis")
        carol = EighthSponsor.objects.create(first_name="Carol", last_name="Zed")

        chess = EighthActivity.objects.create(name="Chess")
        chess.rooms.add(gym)
        chess.sponsors.add(ann)

        # The first two blocks use the defaults of the activity, and the third overrides both.
        for day in (1, 2):
            self.sign_up(user, self.schedule(chess, datetime.date(2025, 10, day)))
        override = self.schedule(chess, datetime.date(2025, 10, 3))
        override.rooms.add(library, lab)
        override.sponsors.add(bob, carol)
        self.sign_up(user, override)

        # This one has neither, not even by default.
        self.sign_up(user, self.schedule("Nowhere", datetime.date(2025, 10, 4)))

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual([{"name": "Gym", "count": 2}, {"name": "200", "count": 1}, {"name": "Library", "count": 1}], stats["top_rooms"])
        # The two sponsors named Lewis are different people.
        self.assertEqual(
            [{"name": "Lewis, Ann", "count": 2}, {"name": "Lewis", "count": 1}, {"name": "Zed", "count": 1}],
            stats["top_sponsors"],
        )

    def test_placeholder_user_is_excluded(self):
        placeholder = User.objects.create(id=HISTORICAL_USER_ID, username="placeholder")
        self.sign_up(placeholder, self.schedule("Chess"))
        self.assertEqual({}, build_eighth_stats(YEAR))
