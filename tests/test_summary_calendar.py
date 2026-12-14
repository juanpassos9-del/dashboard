from datetime import date, datetime
from zoneinfo import ZoneInfo

from execution.summary_calendar import (
    filter_summary_calendar_events,
    find_next_summary_event,
    next_important_summary_calendar_events,
    split_all_summary_calendar_events,
    split_summary_calendar_events,
    summary_calendar_country,
    summary_calendar_impact,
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


def test_calendar_country_aliases_group_usd_and_brl_by_country():
    assert summary_calendar_country({"currency": "United States"}) == ("USD", "Estados Unidos · USD")
    assert summary_calendar_country({"country": "Brasil"}) == ("BRL", "Brasil · BRL")


def test_calendar_filters_apply_country_and_impact_without_mutating_source():
    events = [
        {"currency": "USD", "impact": "HIGH", "event": "Payrolls"},
        {"country": "Brazil", "impact": "LOW", "event": "Retail Sales"},
        {"currency": "EUR", "impact": "MEDIUM", "event": "CPI"},
    ]

    selected = filter_summary_calendar_events(events, {"USD", "BRL"}, {"HIGH", "LOW"})

    assert [event["event"] for event in selected] == ["Payrolls", "Retail Sales"]
    assert summary_calendar_impact(events[1]) == "LOW"
    assert len(events) == 3


def test_next_important_calendar_events_are_chronological_and_skip_low_impact():
    events = [
        {"date": "2026-12-10", "time": "10:00", "impact": "HIGH", "event": "Terceiro"},
        {"date": "2026-12-08", "time": "09:00", "impact": "LOW", "event": "Baixo"},
        {"date": "2026-12-09", "time": "08:30", "impact": "MEDIUM", "event": "Segundo"},
        {"date": "2026-12-08", "time": "14:00", "impact": "HIGH", "event": "Primeiro tarde"},
        {"date": "2026-12-08", "time": "08:00", "impact": "MEDIUM", "event": "Primeiro manhã"},
    ]

    result = next_important_summary_calendar_events(events, date(2026, 12, 7), limit=3)

    assert [event["event"] for event in result] == ["Primeiro manhã", "Primeiro tarde", "Segundo"]
