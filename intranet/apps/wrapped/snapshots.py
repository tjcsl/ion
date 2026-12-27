"""Build the statistics stored in :class:`~intranet.apps.wrapped.models.WrappedSnapshot`.

Everything is computed for all users at once, so the number of queries does not depend on the number of
users. The large tables are streamed, and only the needed columns are loaded. The queries use ``nocache()``
because the numbers must come from the database.
"""

import datetime
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from django.db.models import Count, QuerySet
from django.db.models.functions import ExtractHour, Left, TruncDate
from django.utils import timezone

from ...utils.deletion import HISTORICAL_USER_ID
from ..eighth.models import EighthActivity, EighthScheduledActivity, EighthSignup, EighthSponsor
from ..logs.models import Request

TOP_COUNT = 5
LAST_MINUTE_WINDOW = datetime.timedelta(minutes=10)
#: Lowercase names of rooms that only mean that there is no room yet. Only exact matches count, unlike in
#: ``EighthRoom.to_be_determined``, so that a real room is never left out.
PLACEHOLDER_ROOMS = frozenset(("to be announced", "to be assigned", "to be determined"))
#: What only happens to a signup after its block. A history record with one of these set is not a signup or a switch.
AFTER_BLOCK_FLAGS = ("was_absent", "archived_was_absent", "absence_emailed", "pass_accepted")

DASHBOARD = "dashboard"
#: The first path segments that are counted as page areas, in addition to the dashboard at "/"
PAGE_AREAS = frozenset(
    (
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
    )
)
#: How much of a path is needed to tell its area: the slash, the longest name, and the character after it
AREA_PREFIX_LENGTH = max(map(len, PAGE_AREAS)) + 2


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
        start, end = (datetime.datetime(year, 8, 1, tzinfo=timezone.get_default_timezone()) for year in (self.first_year, self.first_year + 1))
        return start, end


@dataclass
class ScheduledActivityInfo:
    """What the statistics need to know about one scheduled activity."""

    activity_id: int
    block_letter: str
    deadline: datetime.datetime
    attendance_taken: bool
    rooms: Iterable[str]
    sponsors: Iterable[tuple[str, str]]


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
    #: How long before the deadline the user made each of their own on-time signups
    lead_times: list[datetime.timedelta] = field(default_factory=list)


@dataclass
class UsageTally:
    """Running request totals for one user."""

    days: Counter = field(default_factory=Counter)
    hours: Counter = field(default_factory=Counter)
    areas: Counter = field(default_factory=Counter)


def top_counts(counts: Counter, names: Mapping | None = None) -> list[dict]:
    """Return the most common items as name/count pairs, breaking ties by name.

    Args:
        counts: How often each key occurred.
        names: The name of each key, if the keys are not names themselves.
    """
    pairs = ((names[key] if names else key, count) for key, count in counts.items())
    return [{"name": name, "count": count} for name, count in sorted(pairs, key=lambda pair: (-pair[1], pair[0]))[:TOP_COUNT]]


def signups_in_year(year: SchoolYear) -> QuerySet:
    """Return all signups for blocks in the given year, except those of the placeholder for deleted users."""
    return EighthSignup.objects.nocache().filter(scheduled_activity__block__date__range=year.dates).exclude(user_id=HISTORICAL_USER_ID)


def group_values(rows: Iterable[tuple]) -> dict[int, set]:
    """Group (id, value) or (id, value, value, ...) rows into a set of values for each id."""
    groups = defaultdict(set)
    for key, *values in rows:
        groups[key].add(tuple(values) if len(values) > 1 else values[0])
    return dict(groups)


def without_placeholders(rooms: Iterable[str]) -> list[str]:
    """Return the names of the rooms that are not placeholders."""
    return [name for name in rooms if name.lower() not in PLACEHOLDER_ROOMS]


def load_scheduled_activities(year: SchoolYear) -> dict[int, ScheduledActivityInfo]:
    """Return every scheduled activity in the given year by ID, with activity defaults applied to its rooms and sponsors.

    Placeholder rooms are left out only after that. An activity that was moved to a placeholder room did not meet in its default room.
    """
    in_year = {"eighthscheduledactivity__block__date__range": year.dates}
    room = ("eighthroom__name",)
    # Different sponsors can share a last name, which is all that EighthSponsor.name normally shows.
    sponsor = ("eighthsponsor__last_name", "eighthsponsor__first_name")

    rooms = group_values(EighthScheduledActivity.rooms.through.objects.nocache().filter(**in_year).values_list("eighthscheduledactivity_id", *room))
    sponsors = group_values(
        EighthScheduledActivity.sponsors.through.objects.nocache().filter(**in_year).values_list("eighthscheduledactivity_id", *sponsor)
    )
    default_rooms = group_values(EighthActivity.rooms.through.objects.nocache().values_list("eighthactivity_id", *room))
    default_sponsors = group_values(EighthActivity.sponsors.through.objects.nocache().values_list("eighthactivity_id", *sponsor))

    rows = (
        EighthScheduledActivity.objects.nocache()
        .filter(block__date__range=year.dates)
        .values_list("id", "activity_id", "block__date", "block__signup_time", "block__block_letter", "attendance_taken")
    )
    return {
        scheduled_id: ScheduledActivityInfo(
            activity_id=activity_id,
            block_letter=block_letter,
            deadline=timezone.make_aware(datetime.datetime.combine(date, signup_time), timezone.get_default_timezone()),
            attendance_taken=attendance_taken,
            rooms=without_placeholders(rooms.get(scheduled_id) or default_rooms.get(activity_id, ())),
            sponsors=sponsors.get(scheduled_id) or default_sponsors.get(activity_id, ()),
        )
        for scheduled_id, activity_id, date, signup_time, block_letter, attendance_taken in rows
    }


def load_signup_times(signups: QuerySet) -> dict[int, datetime.datetime]:
    """Return when each signup was last made or switched to a different activity, by signup ID.

    Switching activities updates the existing signup, so ``created_time`` can be too early. ``time`` can be
    too late, because it also changes when, for example, attendance is taken. Only the history has the answer.

    When administrators transfer the students of an activity, that is not saved to the history. The new activity
    then first appears in the record of a later change, if at all, so a different activity does not prove that the
    student switched. ``previous_activity_name`` does, because only a switch changes it. Signups without any usable
    record are left out.
    """
    history = (
        EighthSignup.history.filter(id__in=signups.values("id"))
        .nocache()
        .order_by("id", "history_date", "history_id")
        .values_list("id", "previous_activity_name", "history_date", *AFTER_BLOCK_FLAGS)
    )

    times = {}
    previous = None
    for signup_id, previous_activity_name, history_date, *after_block in history.iterator():
        if (signup_id, previous_activity_name) != previous and not any(after_block):
            times[signup_id] = history_date
        previous = (signup_id, previous_activity_name)
    return times


def timing_stats(lead_times: list[datetime.timedelta]) -> dict:
    """Summarize how long before the deadline a user signed up."""
    return {
        "last_minute_signups": sum(lead_time <= LAST_MINUTE_WINDOW for lead_time in lead_times),
        "closest_call_seconds": int(min(lead_times).total_seconds()) if lead_times else None,
        "median_lead_seconds": int(statistics.median(lead_times).total_seconds()) if lead_times else None,
    }


def planning_style(median_lead_seconds: float | None) -> str | None:
    """Return the planning style for a median lead time.

    This is meant to be used when displaying a snapshot. It is not stored, so the limits can change at any time.
    """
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
    signups = signups_in_year(year)
    # The timing of signups that were made by an administrator says nothing about the student.
    own_signup_times = load_signup_times(signups.filter(own_signup=True))
    tallies = defaultdict(EighthTally)

    rows = signups.values_list(
        "id", "user_id", "scheduled_activity_id", "own_signup", "created_time", "after_deadline", "was_absent", "archived_was_absent"
    )
    for signup_id, user_id, scheduled_id, own_signup, created_time, after_deadline, was_absent, archived_was_absent in rows.iterator():
        scheduled = scheduled_activities[scheduled_id]
        tally = tallies[user_id]
        tally.total += 1

        signup_time = own_signup_times.get(signup_id, created_time) if own_signup else None
        lead_time = scheduled.deadline - signup_time if signup_time else None
        # after_deadline is only set once the block is locked, which can happen later than the deadline.
        if after_deadline or (lead_time is not None and lead_time < datetime.timedelta(0)):
            tally.after_deadline += 1
        elif lead_time is not None:
            tally.lead_times.append(lead_time)

        # The year-end cleanup moves was_absent to archived_was_absent.
        tally.absences += scheduled.attendance_taken and (was_absent or archived_was_absent)
        tally.activities[scheduled.activity_id] += 1
        tally.blocks[scheduled.block_letter] += 1
        tally.rooms.update(scheduled.rooms)
        tally.sponsors.update(scheduled.sponsors)

    activity_names = dict(EighthActivity.objects.nocache().values_list("id", "name"))
    sponsor_names = {(sponsor.last_name, sponsor.first_name): sponsor.name for sponsor in EighthSponsor.objects.nocache().order_by("id")}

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
            # Never include anything in here in something that can be shared.
            "private": {"absences": tally.absences},
        }
        for user_id, tally in tallies.items()
    }


def page_area(path: str) -> str | None:
    """Return the area that a path belongs to, or None if it is not a known one.

    Args:
        path: The path, which may have a query string and may be cut off after ``AREA_PREFIX_LENGTH`` characters.
    """
    path = path.partition("?")[0]
    if path == "/":
        return DASHBOARD
    segment = path[1:].partition("/")[0]
    return segment if segment in PAGE_AREAS else None


def build_usage_stats(year: SchoolYear, user_ids: Collection[int]) -> dict[int, dict]:
    """Return the statistics about the given users' visits to Ion in the given year, by user ID.

    The request log can be huge and its ``request`` column is sensitive, so the database does the counting and
    only sends back totals. Users without any requests are included.
    """
    start, end = year.times
    local = {"tzinfo": timezone.get_default_timezone()}
    rows = (
        Request.objects.nocache()
        .filter(user__isnull=False, method="GET", timestamp__gte=start, timestamp__lt=end)
        .exclude(path__startswith="/api")
        .exclude(path__startswith="/wrapped")
        .order_by()
        .values_list("user_id", TruncDate("timestamp", **local), ExtractHour("timestamp", **local), Left("path", AREA_PREFIX_LENGTH))
        .annotate(Count("id"))
    )

    tallies = {user_id: UsageTally() for user_id in user_ids}
    for user_id, day, hour, path, count in rows.iterator():
        if tally := tallies.get(user_id):
            tally.days[day] += count
            tally.hours[hour] += count
            if area := page_area(path):
                tally.areas[area] += count

    return {user_id: usage_stats(tally) for user_id, tally in tallies.items()}


def usage_stats(tally: UsageTally) -> dict:
    """Turn the request totals of one user into statistics. The earliest month and hour win ties."""
    days = sorted(tally.days.items())
    months = Counter()
    for day, count in days:
        months[day.month] += count

    busiest_month = busiest_hour = None
    if days:
        month, count = months.most_common(1)[0]
        busiest_month = {"month": month, "count": count}
        hour, count = min(tally.hours.items(), key=lambda pair: (-pair[1], pair[0]))
        busiest_hour = {"hour": hour, "count": count}

    return {
        "active_days": len(days),
        "top_areas": top_counts(tally.areas),
        "busiest_month": busiest_month,
        "busiest_hour": busiest_hour,
        "requests_by_day": {day.isoformat(): count for day, count in days},
    }


def top_percents(values: Mapping[int, int]) -> dict[int, float | None]:
    """Return how far up each user is among all users, as a "top x percent" number.

    Args:
        values: The value of each user, by user ID. More is better.

    Returns:
        The percentage by user ID. The best of 200 users is in the top 0.5 percent. Users with the same value
        share the best rank among them. Users with a value of zero have no rank, but still count for the others.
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
