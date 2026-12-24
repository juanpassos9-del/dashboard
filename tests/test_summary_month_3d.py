from datetime import date

from execution.summary_month_3d import build_month_calendar_view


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
    assert selected_tile["event_count"] == 1
    assert selected_tile["intensity"] == 1.0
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
    selected_tile = next(tile for tile in view["tiles"] if tile["day"] == 1)
    assert selected_tile["intensity"] == 1.65
    assert selected_tile["height"] > 0.08


def test_month_view_keeps_calendar_grid_when_no_events_match_filters():
    view = build_month_calendar_view(
        [{"date": "2026-12-01", "currency": "BRL", "event": "IPCA", "impact": "HIGH"}],
        2026,
        12,
        countries={"USD"},
        impacts={"MEDIUM"},
    )

    assert len(view["tiles"]) == 31
    assert len(view["surface_z"]) == 6
    assert all(len(row) == 7 for row in view["surface_z"])
    assert all(value == 0.0 for row in view["surface_intensity"] for value in row)
    assert view["points"] == []
    assert view["event_count"] == 0
