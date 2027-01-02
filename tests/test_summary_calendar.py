from datetime import date, datetime
from zoneinfo import ZoneInfo

from execution import fetch_calendar
from execution.fetch_calendar import _parse_biquote_calendar
from execution.fetch_official_us_calendar import parse_bea_ics, parse_fed_calendar
from execution.summary_calendar import (
    apply_summary_calendar_scenario_history,
    filter_summary_calendar_events,
    find_next_summary_event,
    next_important_summary_calendar_events,
    split_all_summary_calendar_events,
    split_summary_calendar_events,
    summary_calendar_country,
    summary_calendar_has_actual,
    summary_calendar_impact,
    summary_day_calendar_brief,
    merge_summary_calendar_updates,
    update_summary_calendar_scenario_history,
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


def test_calendar_range_accepts_multiple_country_ids(monkeypatch):
    captured = {}

    def fake_fetch(**kwargs):
        captured.update(kwargs)
        return [{"date": kwargs["date_from"]}]

    monkeypatch.setattr(fetch_calendar, "_fetch_investing_calendar", fake_fetch)

    rows = fetch_calendar.fetch_investing_calendar_range(
        "2026-12-01",
        "2026-12-31",
        country_ids=["5", "32"],
    )

    assert rows == [{"date": "2026-12-01"}]
    assert captured["country_ids"] == ["5", "32"]


def test_parses_official_bea_ics_into_brasilia_time_without_filling_values():
    payload = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT",
        "SUMMARY:Gross Domestic Product, First Quarter",
        "DTSTART;VALUE=DATE-TIME:20270128T133000Z",
        "UID:bea-gdp-2027q1",
        "END:VEVENT",
        "END:VCALENDAR",
    ])

    rows = parse_bea_ics(payload, today=date(2027, 1, 2))

    assert len(rows) == 1
    assert rows[0]["date"] == "2027-01-28"
    assert rows[0]["time"] == "10:30"
    assert rows[0]["currency"] == "USD"
    assert rows[0]["actual"] == rows[0]["forecast"] == rows[0]["previous"] == "---"


def test_parses_fed_meetings_and_marks_strategy_meeting_separately():
    html = """
    <h4><a>2027 FOMC Meetings</a></h4>
    <div class="fomc-meeting"><div class="fomc-meeting__month">January</div><div class="fomc-meeting__date">26-27</div></div>
    <div class="fomc-meeting"><div class="fomc-meeting__month">October</div><div class="fomc-meeting__date">26-27</div><div>Monetary Policy Strategy Meeting</div></div>
    """

    rows = parse_fed_calendar(html, today=date(2027, 1, 2))

    assert rows[0]["date"] == "2027-01-26"
    assert rows[0]["time"] == ""
    assert rows[0]["event"] == "FOMC · reunião de política monetária"
    assert rows[1]["event"] == "FOMC · reunião de estratégia"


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


def test_day_brief_includes_released_pending_and_upcoming_major_events():
    today = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    events = [
        {"date": "2026-12-18", "time": "08:30", "currency": "USD", "impact": "HIGH", "event": "CPI", "actual": "3.1%", "forecast": "3.2%"},
        {"date": "2026-12-18", "time": "10:00", "currency": "BRL", "impact": "MEDIUM", "event": "Atividade", "actual": "---", "forecast": "0.4%"},
        {"date": "2026-12-18", "time": "14:00", "currency": "USD", "impact": "HIGH", "event": "Fed", "actual": "---", "forecast": "---"},
        {"date": "2026-12-18", "time": "15:00", "currency": "EUR", "impact": "LOW", "event": "Baixo impacto"},
        {"date": "2026-12-19", "time": "09:00", "currency": "USD", "impact": "HIGH", "event": "Amanhã"},
    ]

    selected, counts = summary_day_calendar_brief(events, today, now)

    assert [(row["event"]["event"], row["state"]) for row in selected] == [
        ("CPI", "DIVULGADO"),
        ("Atividade", "HORÁRIO PASSOU · RESULTADO PENDENTE"),
        ("Fed", "EM BREVE"),
    ]
    assert counts == {"past": 2, "upcoming": 1, "unknown": 0, "hidden": 0}


def test_day_brief_caps_each_phase_and_reports_hidden_events():
    today = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    events = [
        {"date": "2026-12-18", "time": f"{hour:02d}:00", "currency": "USD", "impact": "HIGH", "event": f"Evento {hour}", "actual": "1" if hour < 12 else "---"}
        for hour in (8, 9, 10, 14, 15, 16, 17)
    ]

    selected, counts = summary_day_calendar_brief(events, today, now, limit_per_phase=2)

    assert len(selected) == 4
    assert counts["past"] == 3
    assert counts["upcoming"] == 4
    assert counts["hidden"] == 3


def test_zero_is_a_valid_released_calendar_value():
    assert summary_calendar_has_actual({"actual": 0})


def test_live_calendar_update_fills_actual_and_preserves_known_value_on_placeholder():
    cached = [{
        "date": "2026-12-18", "time": "08:30", "currency": "USD",
        "impact": "HIGH", "event": "CPI", "actual": "---", "forecast": "3.2%",
    }]
    live = [{
        "date": "2026-12-18", "time": "08:30", "currency": "USD",
        "impact": "HIGH", "event": "CPI", "actual": "3.1%", "forecast": "3.2%", "source": "Investing.com",
    }]

    updated = merge_summary_calendar_updates(cached, live, refreshed_at="2026-12-18T08:32:00-03:00")
    placeholder = merge_summary_calendar_updates(updated, [{**live[0], "actual": "---"}], refreshed_at="2026-12-18T08:33:00-03:00")

    assert updated[0]["actual"] == "3.1%"
    assert updated[0]["summary_refreshed_at"] == "2026-12-18T08:32:00-03:00"
    assert placeholder[0]["actual"] == "3.1%"


def test_biquote_calendar_values_are_normalized_to_sao_paulo_and_keep_zero():
    events = _parse_biquote_calendar([{
        "id": "a:123",
        "time": "2026-12-23T13:30:00Z",
        "currency": "USD",
        "countryCode": "US",
        "name": "Core PCE Price Index m/m",
        "importance": "high",
        "actual": 0,
        "forecast": 0.2,
        "previous": 0.3,
        "unit": "percent",
        "multiplier": "none",
        "digits": 1,
        "timeMode": "exact",
        "sourceUrl": "https://bea.gov/",
    }])

    assert len(events) == 1
    assert events[0]["date"] == "2026-12-23"
    assert events[0]["time"] == "10:30"
    assert events[0]["actual"] == "0,0%"
    assert events[0]["forecast"] == "0,2%"
    assert events[0]["source"] == "biquote"
    assert events[0]["actual_source"] == "biquote"
    assert events[0]["source_url"] == "https://bea.gov/"


def test_calendar_merge_matches_same_event_when_provider_time_is_missing():
    cached = [{
        "date": "2026-12-23", "time": "10:30", "currency": "USD",
        "event": "Core PCE Price Index m/m", "actual": "---", "forecast": "0,2%",
        "previous": "0,3%", "source": "ForexFactory/Faireconomy",
    }]
    live = [{
        "date": "2026-12-23", "time": "", "currency": "USD",
        "event": "Core PCE Price Index m/m", "actual": "0,2%", "forecast": "0,3%",
        "previous": "0,3%", "source": "biquote", "actual_source": "biquote",
    }]

    updated = merge_summary_calendar_updates(cached, live, refreshed_at="2026-12-23T10:31:00-03:00")

    assert len(updated) == 1
    assert updated[0]["actual"] == "0,2%"
    assert updated[0]["forecast"] == "0,2%"
    assert updated[0]["previous"] == "0,3%"
    assert updated[0]["forecast_source"] == "ForexFactory/Faireconomy"
    assert updated[0]["actual_source"] == "biquote"


def test_scenario_history_keeps_pre_event_snapshot_and_attaches_realized_branch():
    event = {
        "date": "2026-12-18", "time": "08:30", "currency": "USD", "event": "CPI",
        "forecast": "3.2%", "previous": "3.3%", "actual": "---",
    }
    pre_reading = {
        "surprise_label": "projecao abaixo", "macro_shock": "desinflacionario / dovish",
        "risk_classification": "Risk-on moderado", "asset_impacts": {"DXY": "tende a cair"},
        "operational_summary": "CPI projetado abaixo do anterior.",
    }
    post_reading = {
        "surprise_label": "acima", "macro_shock": "inflacionario / hawkish",
        "risk_classification": "Risk-off moderado", "asset_impacts": {"DXY": "tende a subir"},
        "operational_summary": "CPI veio acima do consenso.",
    }

    history, changed = update_summary_calendar_scenario_history([], event, pre_reading, stage="pre", captured_at="2026-12-18T08:00:00-03:00")
    released = {**event, "actual": "3.4%"}
    history, post_changed = update_summary_calendar_scenario_history(history, released, post_reading, stage="post", captured_at="2026-12-18T08:31:00-03:00")
    history, unchanged = update_summary_calendar_scenario_history(history, released, post_reading, stage="post", captured_at="2026-12-18T08:32:00-03:00")

    assert changed and post_changed and not unchanged
    assert len(history) == 1
    assert history[0]["pre"]["asset_impacts"]["DXY"] == "tende a cair"
    assert history[0]["post"]["asset_impacts"]["DXY"] == "tende a subir"
    assert history[0]["post"]["actual"] == "3.4%"


def test_scenario_history_matches_translated_event_name_when_time_and_currency_are_unique():
    cached_event = {
        "date": "2026-12-18", "time": "08:30", "currency": "USD", "event": "US CPI YoY",
        "forecast": "3.2%", "previous": "3.3%", "actual": "---",
    }
    live_event = {**cached_event, "event": "Consumer Price Index y/y", "actual": "3.4%"}
    reading = {"asset_impacts": {"DXY": "tende a subir"}, "surprise_label": "acima"}

    history, _ = update_summary_calendar_scenario_history([], cached_event, reading, stage="pre", captured_at="2026-12-18T08:00:00-03:00")
    history, changed = update_summary_calendar_scenario_history(history, live_event, reading, stage="post", captured_at="2026-12-18T08:31:00-03:00")

    assert changed
    assert len(history) == 1
    assert history[0]["pre"]["forecast"] == "3.2%"
    assert history[0]["post"]["actual"] == "3.4%"


def test_calendar_reuses_persisted_actual_when_live_cache_has_not_updated_yet():
    stale = [{
        "date": "2026-12-18", "time": "08:30", "currency": "USD", "event": "CPI",
        "actual": "---", "forecast": "3.2%", "previous": "3.3%",
    }]
    history = [{
        "event_id": "2026-12-18|08:30|USD|cpi", "date": "2026-12-18", "time": "08:30", "currency": "USD",
        "event": "CPI", "post": {"actual": "3.1%", "forecast": "3.2%", "previous": "3.3%", "source": "Investing.com", "captured_at": "2026-12-18T08:32:00-03:00"},
    }]

    restored = apply_summary_calendar_scenario_history(stale, history)

    assert restored[0]["actual"] == "3.1%"
    assert restored[0]["summary_actual_from_history"] is True
    assert restored[0]["summary_refreshed_at"] == "2026-12-18T08:32:00-03:00"
    assert stale[0]["actual"] == "---"
