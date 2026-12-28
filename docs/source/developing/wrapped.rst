***********
Ion Wrapped
***********

Ion Wrapped shows students a summary of their school year. An administrator runs a command that stores one ``WrappedSnapshot`` per user and school year, and the page only reads those. For now, ``/wrapped/`` just says that Ion Wrapped is coming soon.

How to run
==========

.. code-block:: bash

    ./manage.py build_wrapped_snapshots --year 2025-2026

Running it again updates the existing snapshots. Options:

- ``--user``: Only write the snapshot of this user. Ranks still include everyone, so this is not much faster.
- ``--skip-logs``: Do not read the request log, and keep the existing usage data. Use this if the log of that year is already gone.
- ``--dry-run``: Compute everything, but do not write anything.

To check the result, open ``/wrapped/debug/?user=<username>``, which also works while Ion Wrapped is disabled. Superusers see everything, and eighth period administrators only see the ``eighth`` section.

When to run
===========

Near the end of the school year, but it also works after August 1:

- **After** attendance has been taken for the last eighth period block.
- **Before** old entries are removed from the request log.
- **Before** ``year_cleanup``. Deleting an account also deletes its signups and its snapshots, so build the snapshots, enable Ion Wrapped, and give seniors time to view theirs before running ``year_cleanup``.

Settings
========

- ``ENABLE_ION_WRAPPED``: Whether students can open ``/wrapped/``.
- ``ION_WRAPPED_YEAR``: The school year to show, such as ``"2025-2026"``. ``None`` means the newest year that has snapshots.

Data layout
===========

Everyone with at least one eighth period signup in the school year gets a snapshot. Durations are in seconds.

.. code-block:: javascript

    {
        "eighth": {
            "total_signups": 82,
            "unique_activities": 17,
            "unique_activities_top_percent": 12.5,  // null for a value of zero
            "after_deadline_signups": 3,
            "top_activities": [{"name": "Chess Club", "count": 20}],  // Up to 5 in each of these lists
            "top_blocks": [{"name": "A", "count": 41}],
            "top_rooms": [{"name": "200", "count": 20}],  // Without PLACEHOLDER_ROOMS
            "top_sponsors": [{"name": "Lewis", "count": 20}],
            "timing": {  // Only on-time signups that users made themselves; null if there are none
                "last_minute_signups": 4,  // In the last 10 minutes
                "closest_call_seconds": 42,
                "median_lead_seconds": 90000  // See planning_style()
            },
            "private": {"absences": 1}
        },
        "usage": {  // GET requests, except /api and /wrapped; null if --skip-logs was used and there was no earlier data
            "active_days": 150,
            "active_days_top_percent": 30.2,
            "top_areas": [{"name": "eighth", "count": 400}],  // Only PAGE_AREAS
            "busiest_month": {"month": 10, "count": 210},
            "busiest_hour": {"hour": 12, "count": 180},
            "requests_by_day": {"2025-09-02": 7}
        }
    }

If you change this layout, increase ``WrappedSnapshot.SCHEMA_VERSION`` and build the snapshots again.

.. warning::

    Anything in ``private`` is only for the user themselves. Never put it in an image or on a page that can be shared.
