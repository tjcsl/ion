"""Build the statistics stored in :class:`~intranet.apps.wrapped.models.WrappedSnapshot`.

Everything is computed for all users at once, with a fixed number of queries, so that building a
whole school year does not get slower per student. Only plain columns are loaded, never model
instances. The queries use ``nocache()`` because the numbers must come from the database.
"""

import datetime
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from django.db.models import QuerySet

from ...utils.deletion import HISTORICAL_USER_ID
from ..eighth.models import EighthActivity, EighthScheduledActivity, EighthSignup, EighthSponsor

TOP_COUNT = 5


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


@dataclass
class ScheduledActivityInfo:
    """What the statistics need to know about one scheduled activity."""

    activity_id: int
    block_letter: str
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


def load_scheduled_activities(year: SchoolYear) -> dict[int, ScheduledActivityInfo]:
    """Return every scheduled activity in the given year by ID, with activity defaults applied to its rooms and sponsors."""
    in_year = {"eighthscheduledactivity__block__date__range": year.dates}
    room = ("eighthroom__name",)
    # Different sponsors can share a last name, which is all that EighthSponsor.name normally shows.
    sponsor = ("eighthsponsor__last_name", "eighthsponsor__first_name")

    rooms = group_values(EighthScheduledActivity.rooms.through.objects.filter(**in_year).values_list("eighthscheduledactivity_id", *room))
    sponsors = group_values(EighthScheduledActivity.sponsors.through.objects.filter(**in_year).values_list("eighthscheduledactivity_id", *sponsor))
    default_rooms = group_values(EighthActivity.rooms.through.objects.values_list("eighthactivity_id", *room))
    default_sponsors = group_values(EighthActivity.sponsors.through.objects.values_list("eighthactivity_id", *sponsor))

    rows = (
        EighthScheduledActivity.objects.nocache()
        .filter(block__date__range=year.dates)
        .values_list("id", "activity_id", "block__block_letter", "attendance_taken")
    )
    return {
        scheduled_id: ScheduledActivityInfo(
            activity_id=activity_id,
            block_letter=block_letter,
            attendance_taken=attendance_taken,
            rooms=rooms.get(scheduled_id) or default_rooms.get(activity_id, ()),
            sponsors=sponsors.get(scheduled_id) or default_sponsors.get(activity_id, ()),
        )
        for scheduled_id, activity_id, block_letter, attendance_taken in rows
    }


def build_eighth_stats(year: SchoolYear) -> dict[int, dict]:
    """Return the 8th period statistics of every user with at least one signup in the given year, by user ID."""
    scheduled_activities = load_scheduled_activities(year)
    tallies = defaultdict(EighthTally)

    signups = signups_in_year(year).values_list("user_id", "scheduled_activity_id", "after_deadline", "was_absent", "archived_was_absent")
    for user_id, scheduled_id, after_deadline, was_absent, archived_was_absent in signups.iterator():
        scheduled = scheduled_activities[scheduled_id]
        tally = tallies[user_id]
        tally.total += 1
        tally.after_deadline += after_deadline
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
            # Never include anything in here in something that can be shared.
            "private": {"absences": tally.absences},
        }
        for user_id, tally in tallies.items()
    }
