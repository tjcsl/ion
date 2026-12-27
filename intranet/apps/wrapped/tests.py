import datetime
from io import StringIO
from unittest.mock import patch

from django.contrib import admin
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from ...test.ion_test import IonTestCase
from ...utils.date import get_senior_graduation_year
from ...utils.deletion import HISTORICAL_USER_ID
from ..eighth.models import EighthActivity, EighthBlock, EighthRoom, EighthScheduledActivity, EighthSignup, EighthSponsor
from ..groups.models import Group
from ..logs.models import Request
from ..users.models import User
from .models import WrappedSnapshot
from .snapshots import SchoolYear, build_eighth_stats, build_usage_stats, page_area, planning_style, top_percents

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

    def test_placeholder_rooms(self):
        user = self.make_user()
        names = ("Gym", "To Be Determined", "TO BE ASSIGNED", "to be announced", "Lab (to be determined)")
        gym, determined, assigned, announced, lab = (EighthRoom.objects.create(name=name) for name in names)

        chess = EighthActivity.objects.create(name="Chess")
        chess.rooms.add(gym)
        undecided = EighthActivity.objects.create(name="Undecided")
        undecided.rooms.add(determined)

        for day, activity, rooms in (
            (1, chess, ()),  # Uses the default room
            (2, chess, (determined,)),  # Only placeholders, which does not mean that the default room was used
            (3, chess, (assigned, announced)),
            (4, chess, (determined, lab)),  # Only the placeholder is left out, and a partial match is not one
            (5, undecided, ()),  # The default room is a placeholder
        ):
            scheduled = self.schedule(activity, datetime.date(2025, 10, day))
            scheduled.rooms.add(*rooms)
            self.sign_up(user, scheduled)

        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual(5, stats["total_signups"])
        self.assertEqual([{"name": "Gym", "count": 1}, {"name": "Lab (to be determined)", "count": 1}], stats["top_rooms"])

    def test_only_placeholder_rooms(self):
        user = self.make_user()
        scheduled = self.schedule("Chess")
        scheduled.rooms.add(EighthRoom.objects.create(name="To Be Determined"))
        self.sign_up(user, scheduled)
        self.assertEqual([], build_eighth_stats(YEAR)[user.id]["top_rooms"])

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
            self.switch(signup, scheduled, datetime.timedelta(days=days))
            self.assertEqual(days * 86400, self.timing(user)["median_lead_seconds"])

        # Later changes that keep the activity, such as taking attendance, make no difference.
        signup.was_absent = True
        signup.save()
        self.set_last_change(signup, DEADLINE + datetime.timedelta(days=1))
        self.assertEqual(3 * 86400, self.timing(user)["median_lead_seconds"])

    def switch(self, signup, scheduled_activity, lead_time):
        """Switch to a different activity the given time before the deadline, saving the same fields as add_user()."""
        signup.previous_activity_name = signup.scheduled_activity.activity.name_with_flags
        signup.scheduled_activity = scheduled_activity
        signup.was_absent = signup.absence_acknowledged = signup.pass_accepted = False
        signup.save()
        self.set_last_change(signup, DEADLINE - lead_time)

    def transfer(self, signup, letter="A"):
        """Move the signup to a new activity like the admin view for transferring students, which does not write any history."""
        destination = self.schedule(f"Transfer {letter}", letter=letter, attendance_taken=True)
        signup.scheduled_activity.eighthsignup_set.update(scheduled_activity=destination)
        signup.refresh_from_db()

    def assert_only_lead_time(self, user, lead_time):
        """Check that the user has a single signup, which is on time and was made the given time before the deadline."""
        stats = build_eighth_stats(YEAR)[user.id]
        self.assertEqual(1, stats["total_signups"])
        self.assertEqual(0, stats["after_deadline_signups"])
        self.assertEqual(lead_time.total_seconds(), stats["timing"]["median_lead_seconds"])

    def test_transfer(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=2))
        self.transfer(signup)
        self.assert_only_lead_time(user, datetime.timedelta(days=2))

    def test_transfer_then_absence_email(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=2))
        self.transfer(signup)
        EighthSignup.objects.filter(id=signup.id).update(was_absent=True)
        call_command("absence_email", "--silent")

        # The command is the first to save the new activity to the history.
        self.assertTrue(EighthSignup.history.filter(scheduled_activity=signup.scheduled_activity, absence_emailed=True).exists())
        self.assert_only_lead_time(user, datetime.timedelta(days=2))

        # Clearing the absence afterwards is not a switch either.
        signup.refresh_from_db()
        signup.was_absent = signup.absence_emailed = False
        signup.save()
        self.assert_only_lead_time(user, datetime.timedelta(days=2))

    def test_switch_then_transfer(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=5))
        EighthSignup.objects.filter(id=signup.id).update(created_time=DEADLINE - datetime.timedelta(days=5))
        self.switch(signup, self.schedule("Second"), datetime.timedelta(days=1))

        # The switch is the last thing that the student did, whether or not something is saved after the transfer.
        self.transfer(signup)
        self.assert_only_lead_time(user, datetime.timedelta(days=1))
        signup.accept_pass()
        self.assert_only_lead_time(user, datetime.timedelta(days=1))

    def test_transfer_then_archiving(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=2))
        self.transfer(signup)
        EighthSignup.objects.filter(id=signup.id).update(was_absent=True)
        signup.refresh_from_db()
        signup.archive_remove_absence()
        self.assert_only_lead_time(user, datetime.timedelta(days=2))

    def test_switch_after_transfer(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=5))
        self.transfer(signup)
        self.switch(signup, self.schedule("Second"), datetime.timedelta(days=1))
        self.assert_only_lead_time(user, datetime.timedelta(days=1))

    def test_switch_back_after_transfer(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=5))
        original = signup.scheduled_activity
        self.transfer(signup)
        # The history contains only the original activity, but the student still made a new choice.
        self.switch(signup, original, datetime.timedelta(days=1))
        self.assert_only_lead_time(user, datetime.timedelta(days=1))

    def test_transfer_then_cleared_absence(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=5))
        self.switch(signup, self.schedule("Second"), datetime.timedelta(days=2))
        self.transfer(signup)
        EighthSignup.objects.filter(id=signup.id).update(was_absent=True)

        # If the absence is cleared before the email is sent, the first record with the new activity looks like any other.
        signup.refresh_from_db()
        signup.was_absent = False
        signup.save()
        self.assert_only_lead_time(user, datetime.timedelta(days=2))

    def test_switching_with_add_user(self):
        # Graduated students cannot sign up.
        user = User.objects.create(username="student", user_type="student", graduation_year=get_senior_graduation_year())
        first, second = self.schedule("First"), self.schedule("Second")
        for scheduled, days in ((first, 3), (second, 2), (first, 1)):
            scheduled.add_user(user, force=True)
            signup = EighthSignup.objects.nocache().get(user=user)
            self.set_last_change(signup, DEADLINE - datetime.timedelta(days=days))
            # Without a request, add_user() does not know that the students did this themselves.
            EighthSignup.objects.filter(id=signup.id).update(own_signup=True)
            self.assert_only_lead_time(user, datetime.timedelta(days=days))

    def test_each_transfer_flag(self):
        for letter, flag in zip("ABCD", ("was_absent", "archived_was_absent", "absence_emailed", "pass_accepted"), strict=True):
            with self.subTest(flag=flag):
                user = self.make_user(f"2026{flag}")
                signup = self.sign_up_before(user, datetime.timedelta(days=2), letter)
                self.transfer(signup, letter)
                setattr(signup, flag, True)
                signup.save()
                self.assert_only_lead_time(user, datetime.timedelta(days=2))

    def test_history_without_signup(self):
        user = self.make_user()
        signup = self.sign_up_before(user, datetime.timedelta(days=2), was_absent=True)
        EighthSignup.objects.filter(id=signup.id).update(created_time=DEADLINE - datetime.timedelta(days=3))
        # The history only starts after the block, so it does not say when the student signed up.
        self.assert_only_lead_time(user, datetime.timedelta(days=3))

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


class TopPercentTest(IonTestCase):
    def test_ties_and_zeros(self):
        # Users 2 and 3 share second place, so user 4 is fourth. User 5 has no rank, but counts as one of the five.
        self.assertEqual({1: 20, 2: 40, 3: 40, 4: 80, 5: None}, top_percents({1: 9, 2: 5, 3: 5, 4: 1, 5: 0}))

    def test_small_groups(self):
        self.assertEqual({}, top_percents({}))
        self.assertEqual({1: 100}, top_percents({1: 3}))
        self.assertEqual({1: None}, top_percents({1: 0}))


class BuildWrappedSnapshotsTest(WrappedDataTestCase):
    def setUp(self):
        # Alice has the most different activities, and Bob has the most active days.
        self.alice, self.bob, self.carol = (self.make_user(f"2026{name}") for name in ("alice", "bob", "carol"))
        for letter, users in {"A": [self.alice, self.bob, self.carol], "B": [self.alice, self.bob], "C": [self.alice]}.items():
            scheduled = self.schedule(f"Activity {letter}", letter=letter)
            for user in users:
                self.sign_up(user, scheduled)
        for day in (1, 2, 3):
            self.visit(self.bob, when=(2025, 10, day, 9))
        self.visit(self.alice)

    def build(self, *args, year="2025-2026", **options):
        out = StringIO()
        call_command("build_wrapped_snapshots", *args, year=year, stdout=out, **options)
        return out.getvalue()

    def data(self, user):
        return WrappedSnapshot.objects.get(user=user).data

    def test_build(self):
        # Users without signups do not get a snapshot, even if they use Ion.
        self.visit(self.make_user("2026nosignups"))

        before = timezone.now()
        self.assertIn("Wrote 3 snapshots.", self.build())
        self.assertEqual({self.alice.id, self.bob.id, self.carol.id}, set(WrappedSnapshot.objects.values_list("user_id", flat=True)))

        snapshot = WrappedSnapshot.objects.get(user=self.alice)
        self.assertEqual("2025-2026", snapshot.school_year)
        self.assertEqual(WrappedSnapshot.SCHEMA_VERSION, snapshot.schema_version)
        self.assertGreaterEqual(snapshot.generated_at, before)
        self.assertEqual({"eighth", "usage"}, set(snapshot.data))
        self.assertEqual(3, snapshot.data["eighth"]["unique_activities"])
        self.assertAlmostEqual(100 / 3, snapshot.data["eighth"]["unique_activities_top_percent"])
        self.assertEqual(1, snapshot.data["usage"]["active_days"])
        self.assertAlmostEqual(200 / 3, snapshot.data["usage"]["active_days_top_percent"])

        self.assertAlmostEqual(200 / 3, self.data(self.bob)["eighth"]["unique_activities_top_percent"])
        self.assertAlmostEqual(100 / 3, self.data(self.bob)["usage"]["active_days_top_percent"])

        # Carol never visited Ion, so there is no rank for that.
        self.assertEqual(0, self.data(self.carol)["usage"]["active_days"])
        self.assertIsNone(self.data(self.carol)["usage"]["active_days_top_percent"])

    def test_run_again(self):
        self.build()
        old = {snapshot.user_id: snapshot for snapshot in WrappedSnapshot.objects.all()}

        # Without any changes, only generated_at changes. The batch size makes no difference.
        self.build(batch_size=1)
        for snapshot in WrappedSnapshot.objects.all():
            self.assertEqual(old[snapshot.user_id].id, snapshot.id)
            self.assertEqual(old[snapshot.user_id].data, snapshot.data)
            self.assertGreater(snapshot.generated_at, old[snapshot.user_id].generated_at)

        # New data is picked up.
        self.sign_up(self.carol, self.schedule("Activity D", letter="D"))
        self.build()
        self.assertEqual(3, WrappedSnapshot.objects.count())
        self.assertEqual(2, self.data(self.carol)["eighth"]["unique_activities"])

    def test_dry_run(self):
        self.assertIn("Dry run: not writing 3 snapshots.", self.build(dry_run=True))
        self.assertFalse(WrappedSnapshot.objects.exists())

    def test_single_user(self):
        self.build()
        everyone = {user: self.data(user) for user in (self.alice, self.bob, self.carol)}
        WrappedSnapshot.objects.filter(user=self.bob).delete()

        # Bob is ranked against everyone, although only his snapshot is written.
        self.build(user="2026bob")
        self.assertEqual(everyone, {user: self.data(user) for user in everyone})

        # This does not depend on the snapshots of the others.
        WrappedSnapshot.objects.all().delete()
        self.build(user="2026bob")
        self.assertEqual(everyone[self.bob], WrappedSnapshot.objects.get().data)

    def test_skip_logs(self):
        self.build()
        old = self.data(self.bob)
        self.sign_up(self.bob, self.schedule("Activity D", letter="D"))
        self.visit(self.bob, when=(2025, 10, 4, 9))
        new_user = self.make_user("2026new")
        self.sign_up(new_user, EighthScheduledActivity.objects.first())

        # The request log is not even read.
        with patch("intranet.apps.wrapped.snapshots.build_usage_stats") as mock:
            self.build(skip_logs=True)
        mock.assert_not_called()

        # 8th period data is updated, while the usage data and its rank stay as they were.
        self.assertEqual(3, self.data(self.bob)["eighth"]["unique_activities"])
        self.assertEqual(25, self.data(self.bob)["eighth"]["unique_activities_top_percent"])
        self.assertEqual(old["usage"], self.data(self.bob)["usage"])
        self.assertIsNotNone(old["usage"]["active_days_top_percent"])
        self.assertIsNone(self.data(new_user)["usage"])

        # A complete run fills in what is missing.
        self.build()
        self.assertEqual(4, self.data(self.bob)["usage"]["active_days"])
        self.assertEqual(0, self.data(new_user)["usage"]["active_days"])

    def test_skip_logs_for_single_user(self):
        self.build()
        old = self.data(self.bob)
        self.build(user="2026bob", skip_logs=True)
        self.assertEqual(old, self.data(self.bob))

    def test_past_year(self):
        # It is already the next school year, which has data as well.
        self.sign_up(self.alice, self.schedule("Next year", datetime.date(2026, 9, 9)))
        self.visit(self.alice, when=(2026, 9, 9, 9))
        self.build()
        expected = self.data(self.alice)

        WrappedSnapshot.objects.all().delete()
        with patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime.datetime(2026, 9, 10))):
            self.build()
        self.assertEqual(expected, self.data(self.alice))
        self.assertEqual({"2025-10-01": 1}, expected["usage"]["requests_by_day"])

        # Both years can exist at the same time.
        self.build(year="2026-2027")
        self.assertEqual(1, WrappedSnapshot.objects.get(user=self.alice, school_year="2026-2027").data["eighth"]["total_signups"])
        self.assertEqual(2, WrappedSnapshot.objects.filter(user=self.alice).count())

    def test_query_count(self):
        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                self.build()
            return len(queries)

        before = count_queries()
        scheduled = list(EighthScheduledActivity.objects.all())
        for i in range(20):
            user = self.make_user(f"2026user{i}")
            for scheduled_activity in scheduled:
                self.sign_up(user, scheduled_activity, own_signup=True, was_absent=True)
            self.visit(user)

        # More users, signups, and requests do not need more queries, as long as they fit in the same batch.
        self.assertEqual(before, count_queries())
        self.assertEqual(23, WrappedSnapshot.objects.count())

    def test_errors(self):
        self.make_user("2026nosignups")
        for options in (
            {"year": "2025"},
            {"year": "2020-2021"},  # No data
            {"batch_size": 0},
            {"user": "nobody"},
            {"user": ""},
            {"user": "2026nosignups"},
        ):
            with self.subTest(options=options), self.assertRaises(CommandError):
                self.build(**options)
        self.assertFalse(WrappedSnapshot.objects.exists())

        # The year is never guessed.
        with self.assertRaises(CommandError):
            call_command("build_wrapped_snapshots")


class WrappedViewTest(WrappedDataTestCase):
    def test_disabled(self):
        self.make_user("2026student")
        self.login("2026student")
        with self.settings(ENABLE_ION_WRAPPED=False):
            self.assertEqual(404, self.client.get("/wrapped/").status_code)

    @override_settings(ENABLE_ION_WRAPPED=True)
    def test_student(self):
        self.make_user("2026student")
        self.login("2026student")
        for path in ("/wrapped", "/wrapped/"):
            response = self.client.get(path)
            self.assertEqual(200, response.status_code)
            self.assertTemplateUsed(response, "wrapped/coming_soon.html")
            self.assertContains(response, "coming soon")

    @override_settings(ENABLE_ION_WRAPPED=True)
    def test_non_student(self):
        User.objects.create(username="teacher", user_type="teacher")
        self.login("teacher")
        self.assertEqual(403, self.client.get("/wrapped/").status_code)

    @override_settings(ENABLE_ION_WRAPPED=True)
    def test_anonymous(self):
        self.assertRedirects(self.client.get("/wrapped/"), "/login?next=/wrapped", fetch_redirect_response=False)


@override_settings(ENABLE_ION_WRAPPED=False)
class WrappedDebugViewTest(WrappedDataTestCase):
    def setUp(self):
        self.student = self.make_user("2026student")
        self.sign_up(self.student, self.schedule("Chess", attendance_taken=True), was_absent=True)
        self.visit(self.student, "/polls")
        call_command("build_wrapped_snapshots", year="2025-2026", stdout=StringIO())
        self.snapshot = WrappedSnapshot.objects.get()

    def login_as(self, username, *groups, **kwargs):
        user = User.objects.create(username=username, **kwargs)
        user.groups.add(*(Group.objects.get_or_create(name=name)[0] for name in groups))
        self.login(username)

    def get(self, username="2026student", path="/wrapped/debug/"):
        return self.client.get(path, {"user": username})

    def test_superuser(self):
        self.login_as("root", user_type="teacher", is_superuser=True)
        response = self.get()
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/json", response["Content-Type"])
        result = response.json()
        self.assertEqual("2026student", result["user"])
        self.assertEqual("2025-2026", result["school_year"])
        self.assertEqual(WrappedSnapshot.SCHEMA_VERSION, result["schema_version"])
        self.assertEqual(self.snapshot.data, result["data"])
        self.assertEqual({"eighth", "usage"}, set(result["data"]))

        # The URL without a trailing slash works as well.
        self.assertEqual("/wrapped/debug", reverse("wrapped_debug"))
        self.assertEqual(result, self.get(path="/wrapped/debug").json())

    def test_eighth_admins(self):
        for group in ("admin_eighth", "admin_all"):
            with self.subTest(group=group):
                self.login_as(f"{group}_user", group, user_type="teacher")
                response = self.get()
                self.assertEqual(200, response.status_code)

                # They can see signup timing and absences.
                data = response.json()["data"]
                self.assertEqual({"eighth": self.snapshot.data["eighth"]}, data)
                self.assertIn("timing", data["eighth"])
                self.assertEqual({"absences": 1}, data["eighth"]["private"])

                # There is no trace of the usage data anywhere in the response.
                for text in ("usage", "active_days", "polls", "requests_by_day", "busiest", "top_areas"):
                    self.assertNotContains(response, text)

    def test_everyone_else(self):
        self.assertRedirects(self.get(), "/login?next=/wrapped/debug%3Fuser%3D2026student", fetch_redirect_response=False)

        # Not even the student or people who can see attendance are allowed to use this page.
        self.login("2026student")
        self.assertEqual(403, self.get().status_code)
        self.login_as("teacher", user_type="teacher")
        self.assertEqual(403, self.get().status_code)
        self.login_as("otheradmin", "admin_announcements", user_type="teacher")
        self.assertEqual(403, self.get().status_code)
        # They cannot find out who has a snapshot either.
        self.assertEqual(403, self.get("nobody").status_code)

    def test_not_found(self):
        self.login_as("root", user_type="teacher", is_superuser=True)
        self.assertEqual(404, self.get("nobody").status_code)
        self.assertEqual(404, self.client.get("/wrapped/debug/").status_code)
        with self.settings(ION_WRAPPED_YEAR="2024-2025"):
            self.assertEqual(404, self.get().status_code)
