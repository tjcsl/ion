"""Build the statistics stored in :class:`~intranet.apps.wrapped.models.WrappedSnapshot`."""

import datetime
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field

from django.db.models import Count
from django.db.models.functions import ExtractHour, Left, TruncDate
from django.utils import timezone

from ..eighth.models import EighthActivity, EighthScheduledActivity, EighthSignup, EighthSponsor
from ..logs.models import Request

TOP_COUNT = 5
LAST_MINUTE_WINDOW = datetime.timedelta(minutes=10)
# Compared in lowercase. EighthRoom.to_be_determined also matches parts of names, which could leave out a real room.
PLACEHOLDER_ROOMS = ("to be announced", "to be assigned", "to be determined")

# The first part of the paths that are counted as page areas, in addition to the dashboard at "/"
PAGE_AREAS = {
    "announcements",
    "bus",
    "courses",
    "eighth",
    "enrichment",
    "events",
    "files",
    "groups",
    "lostfound",
    "polls",
    "preferences",
    "printing",
    "profile",
    "schedule",
    "search",
    "seniors",
}
# Enough of a path to tell its area: the slash, the longest name, and the character after it
AREA_PREFIX_LENGTH = max(len(area) for area in PAGE_AREAS) + 2


@dataclass(frozen=True)
class SchoolYear:
    """A school year, from August 1 through July 31."""

    first_year: int

    @classmethod
    def parse(cls, label: str) -> "SchoolYear":
        """Parse a label such as "2025-2026", raising ``ValueError`` if it is not a school year."""
        match = re.fullmatch(r"([0-9]{4})-([0-9]{4})", label)
        if not match or int(match[2]) != int(match[1]) + 1:
            raise ValueError(f'"{label}" is not a school year such as "2025-2026".')
        return cls(int(match[1]))

    def __str__(self):
        return f"{self.first_year}-{self.first_year + 1}"

    @property
    def dates(self) -> tuple[datetime.date, datetime.date]:
        """The first and the last day of the year."""
        return datetime.date(self.first_year, 8, 1), datetime.date(self.first_year + 1, 7, 31)

    @property
    def times(self) -> tuple[datetime.datetime, datetime.datetime]:
        """The start of the year and the start of the next one, in Ion's timezone."""
        start = datetime.datetime(self.first_year, 8, 1)
        end = datetime.datetime(self.first_year + 1, 8, 1)
        return timezone.make_aware(start), timezone.make_aware(end)


@dataclass
class ScheduledActivityInfo:
    activity_id: int
    block_letter: str
    deadline: datetime.datetime
    attendance_taken: bool
    rooms: set[str]
    sponsors: set[tuple[str, str]]


@dataclass
class EighthTally:
    """Running 8th period totals for one user."""

    total: int = 0
    absences: int = 0
    after_deadline: int = 0
    activities: Counter = field(default_factory=Counter)
    blocks: Counter = field(default_factory=Counter)
    rooms: Counter = field(default_factory=Counter)
    sponsors: Counter = field(default_factory=Counter)
    lead_times: list[datetime.timedelta] = field(default_factory=list)


@dataclass
class UsageTally:
    """Running request totals for one user."""

    days: Counter = field(default_factory=Counter)
    hours: Counter = field(default_factory=Counter)
    areas: Counter = field(default_factory=Counter)


def top_counts(counts: Counter, names: dict | None = None) -> list[dict]:
    """Return the most common items as name/count pairs, breaking ties by name.

    Args:
        counts: How often each key occurred.
        names: The name of each key, if the keys are not names themselves.
    """
    items = [{"name": names[key] if names else key, "count": count} for key, count in counts.items()]
    items.sort(key=lambda item: (-item["count"], item["name"]))
    return items[:TOP_COUNT]


def load_scheduled_activities(year: SchoolYear) -> dict[int, ScheduledActivityInfo]:
    """Return every scheduled activity in the given year by ID."""
    # Unlike select_related(), this shares the same block and activity objects between rows, which saves a lot of memory.
    scheduled_activities = EighthScheduledActivity.objects.filter(block__date__range=year.dates).prefetch_related(
        "block", "rooms", "sponsors", "activity__rooms", "activity__sponsors"
    )
    result = {}
    for scheduled in scheduled_activities:
        block = scheduled.block
        # Placeholders are removed last: an activity moved to one did not meet in its default room.
        rooms = {room.name for room in scheduled.get_true_rooms() if room.name.lower() not in PLACEHOLDER_ROOMS}
        result[scheduled.id] = ScheduledActivityInfo(
            activity_id=scheduled.activity_id,
            block_letter=block.block_letter,
            deadline=timezone.make_aware(datetime.datetime.combine(block.date, block.signup_time)),
            attendance_taken=scheduled.attendance_taken,
            rooms=rooms,
            # Different sponsors can share a last name, which is all that EighthSponsor.name normally shows.
            sponsors={(sponsor.last_name, sponsor.first_name) for sponsor in scheduled.get_true_sponsors()},
        )
    return result


def load_signup_times(year: SchoolYear) -> dict[int, datetime.datetime]:
    """Return when students last signed up or switched, by signup ID.

    Neither ``created_time`` nor ``time`` is right: switching keeps the former, and taking attendance changes the latter.
    A new activity in the history does not prove a switch either, because transfers by administrators are not saved there and
    show up in whatever is saved next. Only a real switch changes ``previous_activity_name``.
    """
    signups = EighthSignup.objects.filter(scheduled_activity__block__date__range=year.dates, own_signup=True)
    history = (
        EighthSignup.history.filter(id__in=signups.values("id"))
        .order_by("id", "history_date", "history_id")
        .values_list("id", "previous_activity_name", "history_date")
    )
    times = {}
    previous = None
    for signup_id, previous_activity_name, history_date in history.iterator():
        if (signup_id, previous_activity_name) != previous:
            times[signup_id] = history_date
        previous = (signup_id, previous_activity_name)
    return times


def timing_stats(lead_times: list[datetime.timedelta]) -> dict:
    """Summarize how long before the deadline a user signed up."""
    if not lead_times:
        return {"last_minute_signups": 0, "closest_call_seconds": None, "median_lead_seconds": None}
    return {
        "last_minute_signups": sum(lead_time <= LAST_MINUTE_WINDOW for lead_time in lead_times),
        "closest_call_seconds": int(min(lead_times).total_seconds()),
        "median_lead_seconds": int(statistics.median(lead_times).total_seconds()),
    }


def planning_style(median_lead_seconds: float | None) -> str | None:
    """Return the planning style for a median lead time. This is for displaying a snapshot and is not stored."""
    if median_lead_seconds is None:
        return None
    lead_time = datetime.timedelta(seconds=median_lead_seconds)
    if lead_time < datetime.timedelta(hours=1):
        return "rushed"
    if lead_time <= datetime.timedelta(hours=24):
        return "steady"
    if lead_time <= datetime.timedelta(days=7):
        return "prudent"
    return "planner"


def build_eighth_stats(year: SchoolYear) -> dict[int, dict]:
    """Return the 8th period statistics of every user with at least one signup in the given year, by user ID."""
    scheduled_activities = load_scheduled_activities(year)
    signup_times = load_signup_times(year)
    tallies = defaultdict(EighthTally)

    signups = EighthSignup.objects.filter(scheduled_activity__block__date__range=year.dates).values_list(
        "id",
        "user_id",
        "scheduled_activity_id",
        "own_signup",
        "created_time",
        "after_deadline",
        "was_absent",
        "archived_was_absent",
        named=True,
    )
    for signup in signups.iterator():
        scheduled = scheduled_activities[signup.scheduled_activity_id]
        tally = tallies[signup.user_id]
        tally.total += 1
        tally.activities[scheduled.activity_id] += 1
        tally.blocks[scheduled.block_letter] += 1
        tally.rooms.update(scheduled.rooms)
        tally.sponsors.update(scheduled.sponsors)
        # year_cleanup moves was_absent to archived_was_absent.
        if scheduled.attendance_taken and (signup.was_absent or signup.archived_was_absent):
            tally.absences += 1

        # When an administrator signed the student up says nothing about the student.
        lead_time = None
        if signup.own_signup:
            signup_time = signup_times.get(signup.id, signup.created_time)
            if signup_time:
                lead_time = scheduled.deadline - signup_time

        # after_deadline is only set once the block is locked, which can happen later than the deadline.
        if signup.after_deadline or (lead_time is not None and lead_time < datetime.timedelta(0)):
            tally.after_deadline += 1
        elif lead_time is not None:
            tally.lead_times.append(lead_time)

    activity_names = dict(EighthActivity.objects.values_list("id", "name"))
    sponsor_names = {(sponsor.last_name, sponsor.first_name): sponsor.name for sponsor in EighthSponsor.objects.order_by("id")}

    return {
        user_id: {
            "total_signups": tally.total,
            "unique_activities": len(tally.activities),
            "after_deadline_signups": tally.after_deadline,
            "top_activities": top_counts(tally.activities, activity_names),
            "top_blocks": top_counts(tally.blocks),
            "top_rooms": top_counts(tally.rooms),
            "top_sponsors": top_counts(tally.sponsors, sponsor_names),
            "timing": timing_stats(tally.lead_times),
            # Never include this in anything that can be shared.
            "private": {"absences": tally.absences},
        }
        for user_id, tally in tallies.items()
    }


def page_area(path: str) -> str | None:
    """Return the area that a path belongs to, or None if it is not a known one."""
    path = path.split("?")[0]
    if path == "/":
        return "dashboard"
    area = path[1:].split("/")[0]
    return area if area in PAGE_AREAS else None


def build_usage_stats(year: SchoolYear, user_ids: Collection[int]) -> dict[int, dict]:
    """Return the statistics about the given users' visits to Ion in the given year, by user ID."""
    # The request log is huge and its "request" column is sensitive, so the database only sends back totals.
    start, end = year.times
    rows = (
        Request.objects.filter(user__isnull=False, method="GET", timestamp__gte=start, timestamp__lt=end)
        .exclude(path__startswith="/api")
        .exclude(path__startswith="/wrapped")
        .order_by()
        .values_list("user_id", TruncDate("timestamp"), ExtractHour("timestamp"), Left("path", AREA_PREFIX_LENGTH))
        .annotate(Count("id"))
    )

    tallies = {user_id: UsageTally() for user_id in user_ids}
    for user_id, day, hour, path, count in rows.iterator():
        if user_id not in tallies:
            continue
        tally = tallies[user_id]
        tally.days[day] += count
        tally.hours[hour] += count
        area = page_area(path)
        if area:
            tally.areas[area] += count

    return {user_id: usage_stats(tally) for user_id, tally in tallies.items()}


def usage_stats(tally: UsageTally) -> dict:
    """Turn the request totals of one user into statistics."""
    months = Counter()
    for day in sorted(tally.days):
        months[day.month] += tally.days[day]

    busiest_month = busiest_hour = None
    if tally.days:
        # max() returns the first one if there is a tie, which is the earliest.
        month = max(months, key=months.get)
        hour = max(sorted(tally.hours), key=tally.hours.get)
        busiest_month = {"month": month, "count": months[month]}
        busiest_hour = {"hour": hour, "count": tally.hours[hour]}

    return {
        "active_days": len(tally.days),
        "top_areas": top_counts(tally.areas),
        "busiest_month": busiest_month,
        "busiest_hour": busiest_hour,
        "requests_by_day": {day.isoformat(): tally.days[day] for day in sorted(tally.days)},
    }


def top_percents(values: dict[int, int]) -> dict[int, float | None]:
    """Return how far up each user is among all users: the best of 200 is in the top 0.5 percent.

    Users with the same value share the best rank among them. A value of zero has no rank, but still counts for the others.
    """
    ranks = {}
    for rank, value in enumerate(sorted(values.values(), reverse=True), start=1):
        ranks.setdefault(value, rank)
    return {user_id: 100 * ranks[value] / len(values) if value > 0 else None for user_id, value in values.items()}


def build_snapshot_data(year: SchoolYear, *, include_usage: bool = True) -> dict[int, dict]:
    """Return the snapshot data of every user with at least one 8th period signup in the given year, by user ID.

    Args:
        year: The school year.
        include_usage: Whether to read the request log. If not, ``usage`` is None.
    """
    eighth = build_eighth_stats(year)
    ranks = top_percents({user_id: stats["unique_activities"] for user_id, stats in eighth.items()})
    for user_id, stats in eighth.items():
        stats["unique_activities_top_percent"] = ranks[user_id]

    usage = {}
    if include_usage:
        usage = build_usage_stats(year, eighth.keys())
        ranks = top_percents({user_id: stats["active_days"] for user_id, stats in usage.items()})
        for user_id, stats in usage.items():
            stats["active_days_top_percent"] = ranks[user_id]

    return {user_id: {"eighth": stats, "usage": usage.get(user_id)} for user_id, stats in eighth.items()}
