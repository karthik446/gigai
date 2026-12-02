"""Fixture dates that hold on any clock (0.4.1, gigai-l7a). Synthetic only.

Code that takes no ``now`` reads the real clock itself: acquire's 60-day publication window
(``filters.published_cutoff``), assess's candidate partition, the index's "stale" check, and every server a journey
starts in a subprocess. A fixture that hard-codes a posting date passes on the day it is written and goes red once
the window outgrows it (about 55 tests did on 2026-12-01, on postings dated 2026-09-20). Such a fixture dates its
postings with :func:`days_ago` and :func:`stamp`: "posted 10 days ago" stays 10 days old whenever the test runs, and
"posted a year ago" stays too old.

A test that freezes the clock instead (``posting_fixtures.NOW`` with ``freeze_scout_new_clock``, or ``now=NOW``
passed in) dates its postings with ``days_ago(n, now=NOW)``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def fixture_now() -> datetime:
    """Today, 00:00 UTC: the real clock, anchored to the day.

    The day, not the second: a fixture built at import and a fixture built inside the test carry the same dates, and
    a board a test serves twice serves the same ``updated_at`` both times (a changed date reads as an edited posting).
    """

    today = datetime.now(UTC).date()
    return datetime(today.year, today.month, today.day, tzinfo=UTC)


def days_ago(days: float, *, now: datetime | None = None) -> datetime:
    """``days`` before ``now`` (default :func:`fixture_now`)."""

    return (fixture_now() if now is None else now) - timedelta(days=days)


def stamp(moment: datetime) -> str:
    """``2026-09-20T00:00:00Z``: the ISO-8601 UTC form board listings and ``PostingRow.published_at`` carry."""

    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def millis(moment: datetime) -> int:
    """Milliseconds since the epoch: Lever's ``createdAt``."""

    return int(moment.timestamp() * 1000)


__all__ = ["days_ago", "fixture_now", "millis", "stamp"]
