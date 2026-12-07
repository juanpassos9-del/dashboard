from datetime import date, datetime
from zoneinfo import ZoneInfo

from execution.summary_calendar import (
    find_next_summary_event,
    split_all_summary_calendar_events,
    split_summary_calendar_events,
)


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


def test_all_calendar_events_include_low_impact_and_holidays_ordered_by_tier():
    events = [
        {"date": "2026-11-30", "time": "08:00", "impact": "LOW", "event": "Baixo"},
        {"date": "2026-11-30", "time": "09:00", "impact": "HIGH", "event": "Alto"},
        {"date": "2026-11-30", "time": "10:00", "impact": "MEDIUM", "event": "Médio"},
        {"date": "2026-12-01", "time": "11:00", "impact": "HOLIDAY", "event": "Feriado"},
    ]

    today, upcoming, _, _ = split_all_summary_calendar_events(events, date(2026, 11, 30))

    assert [event["event"] for event in today] == ["Alto", "Médio", "Baixo"]
    assert [event["event"] for event in upcoming] == ["Feriado"]


def test_finds_next_relevant_event_and_ignores_past_and_low_impact():
    events = [
        {"date": "2026-12-01", "time": "09:00", "impact": "HIGH", "event": "Past"},
        {"date": "2026-12-01", "time": "15:00", "impact": "LOW", "event": "Low"},
        {"date": "2026-12-01", "time": "16:30", "impact": "MEDIUM", "event": "Payrolls"},
        {"date": "2026-12-02", "time": "08:30", "impact": "HIGH", "event": "CPI"},
    ]
    now = datetime(2026, 12, 1, 16, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    event, event_at = find_next_summary_event(events, now)

    assert event["event"] == "Payrolls"
    assert event_at == datetime(2026, 12, 1, 16, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))


def test_next_event_handles_unknown_time_on_today_as_upcoming():
    events = [{"date": "2026-12-01", "time": "All Day", "impact": "HIGH", "event": "Leilão"}]
    now = datetime(2026, 12, 1, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    event, event_at = find_next_summary_event(events, now)

    assert event["event"] == "Leilão"
    assert event_at == now
