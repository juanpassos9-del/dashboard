from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from execution.market_sessions import (
    calculate_session_performance,
    describe_session_performance,
    market_session_state,
)


def test_reports_current_and_next_market_session_in_brasilia_time():
    now = datetime(2026, 10, 5, 11, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    state = market_session_state(now)

    assert [item["region"] for item in state["active"]] == ["EUROPA", "NOVA YORK", "BRASIL"]
    assert state["next"]["region"] == "ÁSIA"
    assert state["next"]["opens_at"].tzinfo == ZoneInfo("America/Sao_Paulo")


def test_calculates_observed_new_york_asset_changes_and_treasury_basis_points():
    index = pd.DatetimeIndex([
        datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc),
        datetime(2026, 10, 5, 13, 35, tzinfo=timezone.utc),
    ])
    candles = pd.DataFrame({
        "S&P 500": [100.0, 101.0],
        "Nasdaq 100": [200.0, 201.0],
        "DXY": [100.0, 99.8],
        "Treasury 10Y": [4.2, 4.25],
        "Ouro": [4000.0, 4010.0],
    }, index=index)
    now = datetime(2026, 10, 5, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    sessions = calculate_session_performance(candles, now)
    new_york = next(session for session in sessions if session["region"] == "NOVA YORK")

    assert new_york["status"] == "aberta"
    assert new_york["assets"]["S&P 500"]["change"] == pytest.approx(1.0)
    assert new_york["assets"]["Treasury 10Y"]["change"] == pytest.approx(5.0)
    assert new_york["assets"]["Treasury 10Y"]["unit"] == "bps"
    assert "Combinação compatível" in describe_session_performance(new_york)


def test_marks_asia_window_partial_when_history_begins_after_its_open():
    index = pd.date_range("2026-10-05T03:00:00Z", periods=4, freq="5min")
    candles = pd.DataFrame({"Nasdaq 100": [200.0, 201.0, 202.0, 203.0]}, index=index)
    now = datetime(2026, 10, 5, 1, 15, tzinfo=ZoneInfo("America/Sao_Paulo"))

    sessions = calculate_session_performance(candles, now)
    asia = next(session for session in sessions if session["region"] == "ÁSIA")

    assert asia["assets"]["Nasdaq 100"]["partial"] is True
