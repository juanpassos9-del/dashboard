from unittest.mock import Mock, patch

import pytest

from execution.oil_intelligence import (
    _request_series,
    _series_metrics,
    extract_oil_asset_quotes,
    fetch_oil_fundamentals,
)
from execution.terminal_market_intelligence import build_terminal_market_brief


def test_series_metrics_calculates_weekly_change_and_seasonal_deviation():
    rows = [
        {"period": "2021-12-17", "value": 100.0},
        {"period": "2022-12-16", "value": 102.0},
        {"period": "2023-12-15", "value": 98.0},
        {"period": "2024-12-20", "value": 101.0},
        {"period": "2025-12-19", "value": 99.0},
        {"period": "2026-12-11", "value": 105.0},
        {"period": "2026-12-18", "value": 110.0},
    ]

    metrics = _series_metrics(rows)

    assert metrics["latest"] == 110.0
    assert metrics["weekly_change"] == 5.0
    assert metrics["seasonal_median"] == 100.0
    assert metrics["seasonal_deviation_pct"] == pytest.approx(10.0)
    assert metrics["seasonal_z"] is not None


def test_fetch_without_eia_key_is_explicit_and_does_not_make_request():
    with patch("execution.oil_intelligence.requests.get") as request:
        result = fetch_oil_fundamentals("")

    request.assert_not_called()
    assert result["status"] == "missing_key"
    assert result["series"] == {}


def test_oil_quote_selection_uses_futures_symbols_and_not_etf_proxies():
    payload = {"categories": {"oil": [
        {"symbol": "BNO", "name": "Brent ETF", "price": 30},
        {"symbol": "BZ=F", "source_symbol": "TVC:UKOIL", "price": 87.96},
        {"symbol": "CL=F", "source_symbol": "TVC:USOIL", "price": 80.62},
    ]}}

    quotes = extract_oil_asset_quotes(payload)

    assert quotes["Brent"]["price"] == 87.96
    assert quotes["WTI"]["price"] == 80.62


def test_oil_quote_selection_ignores_missing_or_invalid_prices():
    assert extract_oil_asset_quotes({"categories": {"oil": [
        {"symbol": "BZ=F", "price": None},
        {"symbol": "CL=F", "price": float("nan")},
    ]}}) == {}


def test_request_series_splits_grouped_eia_rows_by_series_id():
    response = Mock()
    response.json.return_value = {"response": {"data": [
        {"period": "2026-12-18", "series": "WCESTUS1", "value": "422194", "units": "thousand barrels"},
        {"period": "2026-12-18", "series": "WCSSTUS1", "value": "270458", "units": "thousand barrels"},
    ]}}

    with patch("execution.oil_intelligence.requests.get", return_value=response) as request:
        rows = _request_series("test-key", "petroleum/stoc/wstk", ["WCESTUS1", "WCSSTUS1"])

    assert rows["WCESTUS1"][0]["value"] == 422194
    assert rows["WCSSTUS1"][0]["value"] == 270458
    request.assert_called_once()


def test_terminal_market_brief_includes_weekly_oil_context_when_usable():
    oil_data = {
        "latest_period": "2026-12-18",
        "pressure": {"available": True, "score": 24.0, "regime": "Fundamentos mais apertados"},
    }

    brief = build_terminal_market_brief(None, None, None, None, oil_fundamentals=oil_data)

    assert any("Fundamentos do petróleo/EIA" in line for line in brief["evidence"])
    assert any("semanais" in line for line in brief["quality_notes"])
