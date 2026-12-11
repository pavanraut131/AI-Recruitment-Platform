"""Home's week (H1): seven UTC days up to today, oldest first, and the seven before in all."""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.api.v2.dashboard import _week_window, week_series


def test_the_window_is_fourteen_utc_days_ending_tonight() -> None:
    since, until = _week_window(date(2025, 1, 20))
    assert since == datetime(2025, 1, 7, tzinfo=UTC)
    assert until == datetime(2025, 1, 21, tzinfo=UTC)


def test_week_series_fills_missing_days_and_sums_the_previous_week() -> None:
    today = date(2025, 3, 2)  # across the end of February
    resumes = {
        date(2025, 3, 2): 4,
        date(2025, 2, 24): 1,
        date(2025, 2, 23): 2,
        date(2025, 2, 17): 3,
    }
    strong = {date(2025, 2, 28): 1, date(2025, 2, 16): 9}  # the 16th is outside both weeks
    week = week_series(today, resumes, strong)
    assert [(d.date.isoformat(), d.resumes, d.strong_matches) for d in week.days] == [
        ("2025-02-24", 1, 0),
        ("2025-02-25", 0, 0),
        ("2025-02-26", 0, 0),
        ("2025-02-27", 0, 0),
        ("2025-02-28", 0, 1),
        ("2025-03-01", 0, 0),
        ("2025-03-02", 4, 0),
    ]
    assert (week.previous.resumes, week.previous.strong_matches) == (5, 0)
