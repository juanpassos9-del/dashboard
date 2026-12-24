from datetime import date

from execution.summary_month_3d import (
    build_glass_grid_geometry,
    build_month_calendar_view,
    build_week_calendar_view,
    filter_public_calendar_events,
)


def test_month_view_positions_events_in_a_six_week_calendar_and_filters_them():
    events = [
        {
            "date": "2028-02-29",
            "time": "08:30",
            "currency": "USD",
            "event": "CPI",
            "impact": "HIGH",
            "actual": "3.1%",
        },
        {
            "date": "2028-02-12",
            "time": "09:00",
            "currency": "BRL",
            "event": "Retail sales",
            "impact": "LOW",
        },
        {
            "date": "2028-03-01",
            "currency": "USD",
            "event": "Outside month",
            "impact": "HIGH",
        },
        {
            "date": "bad-date",
            "currency": "USD",
            "event": "Invalid date",
            "impact": "HIGH",
        },
    ]

    view = build_month_calendar_view(
        events,
        2028,
        2,
        countries={"USD"},
        impacts={"HIGH", "MEDIUM"},
        selected_date=date(2028, 2, 29),
    )

    assert len(view["tiles"]) == 29
    assert view["event_count"] == 1
    assert view["event_days"] == 1
    assert view["points"][0]["date"] == "2028-02-29"
    assert view["points"][0]["x"] == 1.5
    assert view["points"][0]["impact"] == "HIGH"
    assert view["points"][0]["z"] > 2
    selected_tile = next(tile for tile in view["tiles"] if tile["day"] == 29)
    assert selected_tile["selected"] is True
    assert view["selected_date"] == "2028-02-29"


def test_month_view_stacks_multiple_events_on_their_day_without_losing_hover_data():
    events = [
        {"date": "2026-12-01", "currency": "BRL", "event": "IPCA", "impact": "HIGH"},
        {"date": "2026-12-01", "currency": "USD", "event": "Payrolls", "impact": "MEDIUM"},
    ]

    view = build_month_calendar_view(events, 2026, 12, countries={"BRL", "USD"}, impacts={"HIGH", "MEDIUM"})

    assert view["event_count"] == 2
    assert len({point["x"] for point in view["points"]}) == 2
    assert {point["label"] for point in view["points"]} == {"IPCA", "Payrolls"}
    assert view["impact_counts"] == {"HIGH": 1, "MEDIUM": 1}


def test_month_view_keeps_calendar_grid_when_no_events_match_filters():
    view = build_month_calendar_view(
        [{"date": "2026-12-01", "currency": "BRL", "event": "IPCA", "impact": "HIGH"}],
        2026,
        12,
        countries={"USD"},
        impacts={"MEDIUM"},
    )

    assert len(view["tiles"]) == 31
    assert view["points"] == []
    assert view["event_count"] == 0


def test_glass_grid_geometry_marks_the_selected_day_with_a_brighter_cell():
    view = build_month_calendar_view(
        [],
        2026,
        12,
        selected_date=date(2026, 12, 24),
    )

    geometry = build_glass_grid_geometry(view["tiles"])

    assert len(geometry["x"]) == 31 * 4
    assert len(geometry["i"]) == 31 * 2
    assert len(geometry["facecolor"]) == 31 * 2
    assert geometry["selected_x"]
    assert "rgba(66, 232, 213, 0.24)" in geometry["facecolor"]


def test_week_view_has_seven_days_and_selects_today():
    events = [
        {"date": "2026-12-24", "time": "08:30", "currency": "USD", "event": "Claims", "impact": "HIGH"},
        {"date": "2026-12-28", "currency": "USD", "event": "Outside week", "impact": "HIGH"},
    ]

    view = build_week_calendar_view(
        events,
        date(2026, 12, 24),
        countries={"USD"},
        impacts={"HIGH", "MEDIUM"},
        selected_date=date(2026, 12, 24),
    )

    assert view["week_start"] == "2026-12-21"
    assert view["week_end"] == "2026-12-27"
    assert len(view["tiles"]) == 7
    assert sum(tile["selected"] for tile in view["tiles"]) == 1
    assert view["selected_date"] == "2026-12-24"
    assert [point["label"] for point in view["points"]] == ["Claims"]


def test_week_view_stacks_same_day_events_and_preserves_actual_values():
    events = [
        {"date": "2026-12-24", "time": "08:30", "currency": "USD", "event": "Claims", "impact": "HIGH", "actual": "210K"},
        {"date": "2026-12-24", "time": "10:00", "currency": "BRL", "event": "Survey", "impact": "MEDIUM", "actual": "2.1"},
    ]

    view = build_week_calendar_view(events, date(2026, 12, 24), countries={"USD", "BRL"})

    assert view["event_count"] == 2
    assert len({point["x"] for point in view["points"]}) == 2
    assert view["points"][0]["actual"] == "210K"
    geometry = build_glass_grid_geometry(view["tiles"])
    assert len(geometry["x"]) == 7 * 4
    assert len(geometry["facecolor"]) == 7 * 2


def test_public_calendar_filter_excludes_forex_factory_rows_and_keeps_other_sources():
    events = [
        {"event": "CPI", "source": "ForexFactory/Faireconomy"},
        {"event": "Payrolls", "source_url": "https://www.forexfactory.com/calendar"},
        {"event": "IPCA", "source": "Investing.com"},
        {"event": "Claims", "source": "biquote"},
    ]

    filtered = filter_public_calendar_events(events)

    assert [event["event"] for event in filtered] == ["IPCA", "Claims"]
