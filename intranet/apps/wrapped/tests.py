import datetime

from django.contrib import admin
from django.db import IntegrityError, connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from ...test.ion_test import IonTestCase
from ...utils.deletion import HISTORICAL_USER_ID
from ..eighth.models import EighthActivity, EighthBlock, EighthRoom, EighthScheduledActivity, EighthSignup, EighthSponsor
from ..logs.models import Request
from ..users.models import User
from .models import WrappedSnapshot
from .snapshots import SchoolYear, build_eighth_stats, build_usage_stats, page_area, planning_style

YEAR = SchoolYear.parse("2025-2026")
# Signups for blocks on 2025-10-01 close at this time, because signup_time is 12:40 by default.
DEADLINE = timezone.make_aware(datetime.datetime(2025, 10, 1, 12, 40))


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

    def visit(self, user, path="/", when=(2025, 10, 1, 9), method="GET"):
        """Log a request at the given local time."""
        request = Request.objects.create(user=user, path=path, method=method, ip="", user_agent="", request='{"headers": "secret"}')
        if isinstance(when, tuple):
            when = timezone.make_aware(datetime.datetime(*when))
        Request.objects.filter(id=request.id).update(timestamp=when)

    def set_last_change(self, signup, when):
        """Pretend that the last change to the given signup happened at the given time."""
        record = signup.history.latest("history_date", "history_id")
        EighthSignup.history.filter(history_id=record.history_id).update(history_date=when)

    def sign_up_before(self, user, lead_time, letter="A", **kwargs):
        """Sign the user up for a new activity on 2025-10-01, the given time before the deadline."""
        signup = self.sign_up(user, self.schedule(f"Activity {letter}", letter=letter), **{"own_signup": True, **kwargs})
        self.set_last_change(signup, DEADLINE - lead_time)
        return signup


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


class SignupTimingTest(WrappedDataTestCase):
    def timing(self, user):
        return build_eighth_stats(YEAR)[user.id]["timing"]

    def test_lead_times(self):
        user = self.make_user()
        self.sign_up_before(user, datetime.timedelta(days=2), "A")
        self.sign_up_before(user, datetime.timedelta(hours=1), "B")
        self.sign_up_before(user, datetime.timedelta(minutes=3), "C")
        self.assertEqual({"last_minute_signups": 1, "closest_call_seconds": 180, "median_lead_seconds": 3600}, self.timing(user))

        # With an even number of signups, the median is between the middle two.
        self.sign_up_before(user, datetime.timedelta(hours=3), "D")
        self.assertEqual(7200, self.timing(user)["median_lead_seconds"])

    def test_last_minute_window(self):
        user = self.make_user()
        second = datetime.timedelta(seconds=1)
        # Exactly at the deadline and exactly 10 minutes before both count. One second outside of that does not.
        for letter, lead_time in zip("ABCD", (0 * second, 600 * second, 601 * second, -1 * second), strict=True):
            self.sign_up_before(user, lead_time, letter)

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual({"last_minute_signups": 2, "closest_call_seconds": 0, "median_lead_seconds": 600}, stats["timing"])
        self.assertEqual(1, stats["after_deadline_signups"])

    def test_late_signups(self):
        user = self.make_user()
        # The block was locked early, so this signup is late even though it was made before the deadline.
        self.sign_up_before(user, datetime.timedelta(minutes=5), "A", after_deadline=True)
        self.sign_up_before(user, datetime.timedelta(minutes=-5), "B")

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual(2, stats["after_deadline_signups"])
        self.assertEqual({"last_minute_signups": 0, "closest_call_seconds": None, "median_lead_seconds": None}, stats["timing"])

    def test_signups_by_administrators(self):
        user = self.make_user()
        self.sign_up_before(user, datetime.timedelta(minutes=5), "A", own_signup=False)
        # Administrators can move students at any time. That is not the student being late.
        self.sign_up_before(user, datetime.timedelta(minutes=-5), "B", own_signup=False)

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual(2, stats["total_signups"])
        self.assertEqual(0, stats["after_deadline_signups"])
        self.assertEqual({"last_minute_signups": 0, "closest_call_seconds": None, "median_lead_seconds": None}, stats["timing"])

    def test_switching_activities(self):
        user = self.make_user()
        first, second = self.schedule("First"), self.schedule("Second")

        signup = self.sign_up(user, first, own_signup=True)
        self.set_last_change(signup, DEADLINE - datetime.timedelta(days=5))
        EighthSignup.objects.filter(id=signup.id).update(created_time=DEADLINE - datetime.timedelta(days=5))
        self.assertEqual(5 * 86400, self.timing(user)["median_lead_seconds"])

        # Switching counts from the time of the switch, although it is still the same signup.
        for scheduled, days in ((second, 4), (first, 3)):
            signup.scheduled_activity = scheduled
            signup.save()
            self.set_last_change(signup, DEADLINE - datetime.timedelta(days=days))
            self.assertEqual(days * 86400, self.timing(user)["median_lead_seconds"])

        # Later changes that keep the activity, such as taking attendance, make no difference.
        signup.was_absent = True
        signup.save()
        self.set_last_change(signup, DEADLINE + datetime.timedelta(days=1))
        self.assertEqual(3 * 86400, self.timing(user)["median_lead_seconds"])

    def test_missing_history(self):
        user = self.make_user()
        signup = self.sign_up(user, self.schedule("Chess"), own_signup=True)
        EighthSignup.history.all().delete()
        EighthSignup.objects.filter(id=signup.id).update(created_time=DEADLINE - datetime.timedelta(hours=2))
        self.assertEqual(7200, self.timing(user)["median_lead_seconds"])

        # Without any known time, the signup still counts, but not for the timing.
        EighthSignup.objects.filter(id=signup.id).update(created_time=None)
        self.assertIsNone(self.timing(user)["median_lead_seconds"])

    def test_daylight_saving_time(self):
        # The clocks go back on 2025-11-02, so one local day before this deadline is 25 hours.
        user = self.make_user()
        signup = self.sign_up(user, self.schedule("Chess", datetime.date(2025, 11, 2)), own_signup=True)
        self.set_last_change(signup, timezone.make_aware(datetime.datetime(2025, 11, 1, 12, 40)))
        self.assertEqual(25 * 3600, self.timing(user)["median_lead_seconds"])

    def test_planning_style(self):
        hour, day = 3600, 86400
        for seconds, style in (
            (None, None),
            (0, "rushed"),
            (hour - 1, "rushed"),
            (hour, "steady"),
            (day, "steady"),
            (day + 1, "prudent"),
            (7 * day, "prudent"),
            (7 * day + 1, "planner"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(style, planning_style(seconds))


class UsageStatsTest(WrappedDataTestCase):
    def setUp(self):
        self.user = self.make_user()

    def usage(self):
        return build_usage_stats(YEAR, [self.user.id])[self.user.id]

    def test_no_requests(self):
        self.assertEqual(
            {"active_days": 0, "top_areas": [], "busiest_month": None, "busiest_hour": None, "requests_by_day": {}},
            self.usage(),
        )

    def test_counts(self):
        self.visit(self.user, "/", (2025, 10, 1, 9))
        self.visit(self.user, "/eighth/signup/12", (2025, 10, 1, 9, 59))
        self.visit(self.user, "/eighth", (2025, 10, 1, 10))
        self.visit(self.user, "/bus", (2026, 3, 2, 10))
        self.visit(self.user, "/eighth", (2026, 3, 2, 22))

        # Only GET requests of the given users are counted.
        self.visit(self.user, "/eighth/signup", (2026, 4, 1, 9), method="POST")
        self.visit(self.make_user("2026other"), "/polls")
        self.visit(None, "/polls")

        self.assertEqual(
            {
                "active_days": 2,
                "top_areas": [{"name": "eighth", "count": 3}, {"name": "bus", "count": 1}, {"name": "dashboard", "count": 1}],
                "busiest_month": {"month": 10, "count": 3},
                "busiest_hour": {"hour": 9, "count": 2},
                "requests_by_day": {"2025-10-01": 3, "2026-03-02": 2},
            },
            self.usage(),
        )
        self.assertEqual({self.user.id}, set(build_usage_stats(YEAR, [self.user.id])))

    def test_ties(self):
        # September is earlier in the school year than January.
        self.visit(self.user, when=(2026, 1, 5, 8))
        self.visit(self.user, when=(2025, 9, 5, 7))
        usage = self.usage()
        self.assertEqual({"month": 9, "count": 1}, usage["busiest_month"])
        self.assertEqual({"hour": 7, "count": 1}, usage["busiest_hour"])

    def test_local_days(self):
        # 23:59 and 00:00 local time are different days, although both are on 2025-10-02 in UTC.
        self.visit(self.user, when=(2025, 10, 1, 23, 59, 59))
        self.visit(self.user, when=(2025, 10, 2, 0, 0, 0))
        usage = self.usage()
        self.assertEqual({"2025-10-01": 1, "2025-10-02": 1}, usage["requests_by_day"])
        self.assertEqual({"hour": 0, "count": 1}, usage["busiest_hour"])

        # The UTC offset is 4 hours in summer but 5 hours in winter.
        Request.objects.all().delete()
        self.visit(self.user, when=datetime.datetime(2025, 9, 10, 4, 30, tzinfo=datetime.UTC))
        self.visit(self.user, when=datetime.datetime(2025, 12, 10, 4, 30, tzinfo=datetime.UTC))
        self.assertEqual({"2025-09-10": 1, "2025-12-09": 1}, self.usage()["requests_by_day"])

    def test_year_boundaries(self):
        self.visit(self.user, when=(2025, 7, 31, 23, 59, 59))
        self.visit(self.user, when=(2025, 8, 1, 0, 0, 0))
        self.visit(self.user, when=(2026, 7, 31, 23, 59, 59))
        self.visit(self.user, when=(2026, 8, 1, 0, 0, 0))
        self.assertEqual({"2025-08-01": 1, "2026-07-31": 1}, self.usage()["requests_by_day"])

    def test_excluded_paths(self):
        # These do not even make a day active.
        for path in ("/api", "/api/", "/api/blocks?format=json", "/wrapped", "/wrapped/debug?user=x"):
            self.visit(self.user, path)
        self.assertEqual(0, self.usage()["active_days"])

        # Unknown paths make a day active, but are not a page area.
        self.visit(self.user, "/wp-login.php")
        usage = self.usage()
        self.assertEqual(1, usage["active_days"])
        self.assertEqual([], usage["top_areas"])

    def test_page_area(self):
        for path, area in (
            ("/", "dashboard"),
            ("/?show_all=1", "dashboard"),
            ("/?next=/eighth", "dashboard"),
            ("/eighth", "eighth"),
            ("/eighth?date=2025-10-01", "eighth"),
            ("/eighth/signup/12?next=/bus", "eighth"),
            ("/announcements", "announcements"),
            ("/announcements/archive", "announcements"),
            ("/announcementsx", None),
            ("/eighthish", None),
            ("//eighth", None),
            ("/Eighth", None),
            ("/logout", None),
            ("/.env", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(area, page_area(path))

                # The result must be the same after the database has cut off the path.
                Request.objects.all().delete()
                self.visit(self.user, path)
                self.assertEqual([{"name": area, "count": 1}] if area else [], self.usage()["top_areas"])

    def test_sensitive_column_is_not_loaded(self):
        self.visit(self.user)
        with CaptureQueriesContext(connection) as queries:
            self.usage()
        self.assertEqual(1, len(queries))
        self.assertNotIn('"request"', queries[0]["sql"])
