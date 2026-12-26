from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import ast
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

from openpyxl import Workbook
import pytest

from execution.oil_intelligence import (
    EIA_SERIES,
    EIA_WPSR_BULK_URL,
    _read_wpsr_workbook,
    _series_metrics,
    build_oil_market_quant,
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


def _sample_wpsr_workbook() -> bytes:
    workbook = Workbook()
    weekly = workbook.active
    weekly.title = "Data 1"
    ids = [series.series_id for series in EIA_SERIES.values()]
    weekly.append(["WPSR Weekly"])
    weekly.append(["Sourcekey", *ids])
    weekly.append(["Date", *ids])
    weekly.append([date(2026, 12, 11), *([100.0] * len(ids))])
    weekly.append([date(2026, 12, 18), *([110.0] * len(ids))])

    four_week = workbook.create_sheet("Data 12")
    four_week.append(["WPSR Four Week"])
    four_week.append(["Sourcekey", ids[0]])
    four_week.append(["Date", "Four-week average"])
    four_week.append([date(2026, 12, 18), 999.0])

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_wpsr_parser_reads_weekly_history_and_ignores_four_week_tabs():
    rows = _read_wpsr_workbook(_sample_wpsr_workbook(), history_length=1)

    assert rows["crude_stocks"] == [{"period": "2026-12-18", "value": 110.0}]
    assert all(len(series_rows) == 1 for series_rows in rows.values())


def test_fetch_uses_public_wpsr_bulk_file_without_api_key():
    response = Mock(content=_sample_wpsr_workbook())
    with patch("execution.oil_intelligence.requests.get", return_value=response) as request:
        result = fetch_oil_fundamentals()

    request.assert_called_once()
    assert request.call_args.args[0] == EIA_WPSR_BULK_URL
    assert "params" not in request.call_args.kwargs
    assert result["status"] == "ok"
    assert result["source"].startswith("EIA Weekly Petroleum Status Report")
    assert result["series"]["crude_stocks"][0] == {"period": "2026-12-18", "value": 110.0}


def test_oil_module_import_does_not_require_xlsx_parser_at_dashboard_startup():
    code = """
import builtins
original_import = builtins.__import__
def import_without_openpyxl(name, *args, **kwargs):
    if name == 'openpyxl' or name.startswith('openpyxl.'):
        raise ImportError('openpyxl intentionally unavailable in startup test')
    return original_import(name, *args, **kwargs)
builtins.__import__ = import_without_openpyxl
from execution.oil_intelligence import EIA_SERIES, extract_oil_asset_quotes, fetch_oil_fundamentals
assert len(EIA_SERIES) == 9
assert callable(extract_oil_asset_quotes)
assert callable(fetch_oil_fundamentals)
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )


def test_dashboard_defers_oil_module_import_until_oil_data_is_requested():
    dashboard_path = Path(__file__).resolve().parents[1] / "commercial_dash.py"
    tree = ast.parse(dashboard_path.read_text(encoding="utf-8"))

    top_level_oil_imports = [
        node for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "execution.oil_intelligence"
    ]
    assert top_level_oil_imports == []


def test_oil_dashboard_path_does_not_require_or_read_an_eia_api_key():
    root = Path(__file__).resolve().parents[1]
    oil_sources = [
        (root / "commercial_dash.py").read_text(encoding="utf-8"),
        (root / "execution" / "oil_intelligence.py").read_text(encoding="utf-8"),
    ]

    assert all("EIA_API_KEY" not in source for source in oil_sources)


def _sample_oil_quant_fundamentals(direction: str = "bullish"):
    start = date(2024, 1, 5)
    series = {key: [] for key in EIA_SERIES}
    values = {
        "crude_stocks": [400_000 + ((index % 3) - 1) * 8 for index in range(16)],
        "crude_production": [13_000 + ((index % 4) - 1.5) * 30 for index in range(16)],
        "crude_imports": [6_000 + ((index % 4) - 1.5) * 50 for index in range(16)],
        "crude_exports": [4_000 + ((index % 3) - 1) * 40 for index in range(16)],
        "product_supplied": [20_000 + ((index % 4) - 1.5) * 60 for index in range(16)],
        "refinery_utilization": [90 + ((index % 3) - 1) * 0.3 for index in range(16)],
    }
    if direction == "bullish":
        values["crude_stocks"][-1] -= 35
        values["crude_production"][-1] = 12_000
        values["crude_imports"][-1] = 5_000
        values["crude_exports"][-1] = 4_500
        values["product_supplied"][-1] = 22_000
        values["refinery_utilization"][-1] = 95
    else:
        values["crude_stocks"][-1] += 35
        values["crude_production"][-1] = 14_000
        values["crude_imports"][-1] = 7_000
        values["crude_exports"][-1] = 3_500
        values["product_supplied"][-1] = 18_000
        values["refinery_utilization"][-1] = 85

    for key, observations in values.items():
        series[key] = sorted([
            {"period": (start + timedelta(weeks=index)).isoformat(), "value": float(value)}
            for index, value in enumerate(observations)
        ], key=lambda row: row["period"], reverse=True)
    latest_period = max(row["period"] for rows in series.values() for row in rows)
    return {"series": series, "latest_period": latest_period}


def test_oil_market_quant_maps_tightening_balance_to_bullish_bias():
    fundamentals = _sample_oil_quant_fundamentals("bullish")
    now = datetime.fromisoformat(fundamentals["latest_period"]).replace(tzinfo=timezone.utc) + timedelta(days=5)

    result = build_oil_market_quant(fundamentals, now=now)

    assert result["available"] is True
    assert result["direction"] == "bullish"
    assert result["score"] >= 20
    assert result["coverage_pct"] >= 40


def test_oil_market_quant_maps_looser_balance_to_bearish_bias():
    fundamentals = _sample_oil_quant_fundamentals("bearish")
    now = datetime.fromisoformat(fundamentals["latest_period"]).replace(tzinfo=timezone.utc) + timedelta(days=5)

    result = build_oil_market_quant(fundamentals, now=now)

    assert result["available"] is True
    assert result["direction"] == "bearish"
    assert result["score"] <= -20


def test_hormuz_ais_and_price_confirmation_do_not_change_fundamental_score():
    fundamentals = _sample_oil_quant_fundamentals("bullish")
    now = datetime.fromisoformat(fundamentals["latest_period"]).replace(tzinfo=timezone.utc) + timedelta(days=5)
    baseline = build_oil_market_quant(fundamentals, now=now)
    observed = build_oil_market_quant(
        fundamentals,
        hormuz_context={"observed": True, "recent_tanker_count": 5, "latest_age_seconds": 20},
        price_context={"Brent": {"change_pct": 0.8, "fresh": True}},
        now=now,
    )

    assert observed["score"] == baseline["score"]
    assert observed["hormuz"]["included_in_directional_score"] is False
    assert observed["price_confirmation"].startswith("Preço confirma")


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


def test_terminal_market_brief_includes_weekly_oil_context_when_usable():
    oil_data = {
        "latest_period": "2026-12-18",
        "pressure": {"available": True, "score": 24.0, "regime": "Fundamentos mais apertados"},
    }

    brief = build_terminal_market_brief(None, None, None, None, oil_fundamentals=oil_data)

    assert any("Fundamentos do petróleo/EIA" in line for line in brief["evidence"])
    assert any("semanais" in line for line in brief["quality_notes"])
