***********
Ion Wrapped
***********

Ion Wrapped shows students a summary of their school year. The statistics are not computed when somebody opens the page. Instead, an administrator runs a command that stores one ``WrappedSnapshot`` for each user and school year.

The page for students at ``/wrapped/`` currently only says that Ion Wrapped is coming soon.

Building the snapshots
======================

.. code-block:: bash

    ./manage.py build_wrapped_snapshots --year 2025-2026

Run this near the end of the school year:

- **After** attendance has been taken for the last eighth period block. Everything that is in the database counts, including signups for blocks that have not happened yet.
- **Before** ``year_cleanup``, ``delete_users``, or anything else that deletes graduated students. Deleting a user also deletes their signups. If it is too late for that, their classmates' ranks will be wrong as well, because there are fewer people to compare them to.
- **Before** old entries are removed from the request log.

.. warning::

    Building the snapshots before ``year_cleanup`` is not enough. Deleting an account also deletes its snapshots, so seniors need time to view theirs before ``year_cleanup`` deletes their accounts. Build the snapshots, enable Ion Wrapped, and only run ``year_cleanup`` after seniors have had that time.

It is fine to run the command after August 1, because the school year only depends on ``--year``. A school year goes from August 1 through July 31.

Running the command again updates the existing snapshots. Either all of them are written or, if something goes wrong, none.

Options:

- ``--year``: The school year. Required.
- ``--user``: Only write the snapshot of the user with this username. This takes about as long as writing all of them, because the ranks still include everyone. The ranks of the others are not updated.
- ``--skip-logs``: Do not read the request log, which is the slowest part. Existing usage data and its rank are kept, and users without any get ``null``. Also use this to update snapshots after the request log of that year has been removed. Otherwise, their usage data would be replaced with zeros.
- ``--dry-run``: Compute everything, but do not write anything.
- ``--batch-size``: How many snapshots to write per query.

Snapshots are never deleted automatically.

Settings
========

- ``ENABLE_ION_WRAPPED``: Whether students can open ``/wrapped/``.
- ``ION_WRAPPED_YEAR``: The school year to show, such as ``"2025-2026"``. ``None`` means the newest year that has snapshots.

Checking a snapshot
===================

``/wrapped/debug/?user=<username>`` returns the stored snapshot of a user as JSON. It works even if ``ENABLE_ION_WRAPPED`` is ``False``, so use it to check the results before enabling Ion Wrapped. Superusers can see everything. Eighth period administrators can only see the ``eighth`` section. Nobody else has access.

What is in a snapshot
=====================

Everyone with at least one eighth period signup in the school year gets a snapshot, even if they are not a student anymore. ``data`` contains only raw numbers and names, and all durations are in seconds:

.. code-block:: javascript

    {
        "eighth": {
            "total_signups": 82,
            "unique_activities": 17,
            "unique_activities_top_percent": 12.5,
            "after_deadline_signups": 3,
            "top_activities": [{"name": "Chess Club", "count": 20}],  // Up to 5 in each of these lists
            "top_blocks": [{"name": "A", "count": 41}],
            "top_rooms": [{"name": "200", "count": 20}],
            "top_sponsors": [{"name": "Lewis", "count": 20}],
            "timing": {
                "last_minute_signups": 4,
                "closest_call_seconds": 42,
                "median_lead_seconds": 90000
            },
            "private": {"absences": 1}
        },
        "usage": {
            "active_days": 150,
            "active_days_top_percent": 30.2,
            "top_areas": [{"name": "eighth", "count": 400}],
            "busiest_month": {"month": 10, "count": 210},
            "busiest_hour": {"hour": 12, "count": 180},
            "requests_by_day": {"2025-09-02": 7}
        }
    }

.. warning::

    Anything in ``private`` is only for the user themselves. Never put it in an image or on a page that can be shared.

- ``after_deadline_signups`` includes signups that Ion marked as after the deadline, and signups that users made themselves after the block's signup time. Other changes by administrators do not count.
- ``timing`` only includes signups that users made themselves and that were not after the deadline. If they switched activities, the time of the last switch counts. Being transferred to a different activity by an administrator does not change that time. Transfers are not saved to the history, so switches are recognized by a change of ``previous_activity_name``, which transfers leave alone. Changes to signups that already have an absence, an absence email or an accepted pass are ignored. ``last_minute_signups`` are those in the last 10 minutes. ``planning_style()`` in ``snapshots.py`` turns the median into a planning style when displaying it.
- ``top_rooms`` uses the default rooms of an activity if none were set for that block. Rooms named exactly "To Be Announced", "To Be Assigned" or "To Be Determined", ignoring case, are left out. If those are the only rooms set for a block, the default rooms are not used instead. To leave out another name, add it to ``PLACEHOLDER_ROOMS`` in ``snapshots.py``.
- ``absences`` includes absences that ``year_cleanup`` has archived.
- ``usage`` only includes ``GET`` requests, and nothing below ``/api`` or ``/wrapped``. ``active_days`` is the number of different days with such a request. ``top_areas`` only includes the pages listed in ``PAGE_AREAS``.
- The ``top_percent`` ranks compare users with everyone who gets a snapshot for that year. 5 means that the user is in the top 5 percent. Users with the same value share a rank, and there is no rank for a value of zero.

If you change this layout, increase ``WrappedSnapshot.SCHEMA_VERSION`` and build the snapshots again without ``--skip-logs``.
