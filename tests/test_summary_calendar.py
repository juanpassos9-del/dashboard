from datetime import date

from execution.summary_calendar import split_summary_calendar_events


def test_summary_calendar_splits_today_and_upcoming_events_by_impact():
    events = [
        {"date": "2026-11-30", "time": "08:30", "impact": "HIGH", "event": "Payrolls"},
        {"date": "2026-12-01", "time": "10:00", "impact": "MEDIUM", "event": "PMI"},
        {"date": "2026-12-02", "time": "10:00", "impact": "LOW", "event": "Low impact"},
        {"date": "2026-12-07", "time": "08:00", "impact": "HIGH", "event": "Next week"},
        {"date": "invalid", "time": "09:00", "impact": "HIGH", "event": "Bad date"},
    ]

    today, upcoming, week_start, week_end = split_summary_calendar_events(events, date(2026, 11, 30))

    assert [event["event"] for event in today] == ["Payrolls"]
    assert [event["event"] for event in upcoming] == ["PMI"]
    assert week_start == date(2026, 12, 1)
    assert week_end == date(2026, 12, 6)


def test_sunday_preview_shows_the_next_calendar_week():
    events = [
        {"date": "2026-11-29", "time": "11:00", "impact": "HIGH", "event": "Today"},
        {"date": "2026-11-30", "time": "09:00", "impact": "HIGH", "event": "Monday"},
        {"date": "2026-12-06", "time": "11:00", "impact": "MEDIUM", "event": "Sunday"},
        {"date": "2026-12-07", "time": "09:00", "impact": "HIGH", "event": "Following week"},
    ]

    today, upcoming, week_start, week_end = split_summary_calendar_events(events, date(2026, 11, 29))

    assert [event["event"] for event in today] == ["Today"]
    assert [event["event"] for event in upcoming] == ["Monday", "Sunday"]
    assert week_start == date(2026, 11, 30)
    assert week_end == date(2026, 12, 6)


def test_empty_or_missing_calendar_returns_empty_agendas():
    today, upcoming, week_start, week_end = split_summary_calendar_events(None, date(2026, 11, 29))
    assert not today and not upcoming
    assert week_start == date(2026, 11, 30)
    assert week_end == date(2026, 12, 6)
