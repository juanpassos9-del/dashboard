import numpy as np
import pandas as pd
import pytest

from execution import terminal_us


def _frame(values):
    return pd.DataFrame(
        {"Close": values, "Volume": [1000] * len(values)},
        index=pd.bdate_range("2026-08-01", periods=len(values)),
    )


def test_us_report_calculates_returns_relative_to_spy_and_sector_breadth(monkeypatch):
    monkeypatch.setattr(terminal_us, "ASSET_UNIVERSE", (
        {"symbol": "AAA", "ticker": "AAA", "name": "Alpha", "class": "Ação", "sector": "Tech"},
        {"symbol": "BBB", "ticker": "BBB", "name": "Beta", "class": "Ação", "sector": "Tech"},
    ))
    monkeypatch.setattr(terminal_us, "BENCHMARK_TICKER", "SPY")
    values = np.arange(100.0, 130.0)
    report = terminal_us.build_terminal_us_report({
        "AAA": _frame(values * 1.02),
        "BBB": _frame(np.arange(130.0, 100.0, -1.0) * 0.99),
        "SPY": _frame(values),
    })

    alpha = next(row for row in report["rows"] if row["symbol"] == "AAA")
    assert alpha["relative_5d"] == pytest.approx(((129 * 1.02) / (124 * 1.02) - 1) * 100 - ((129 / 124) - 1) * 100)
    assert report["sectors"][0]["weekly_breadth"] == 50
    assert report["benchmark"]["symbol"] == "SPY"
    assert report["coverage"] == {"available": 2, "universe": 2}


def test_us_rotation_visualization_supports_2d_and_3d():
    sectors = [{
        "sector": "Tecnologia", "weekly": 1.2, "monthly": 3.0,
        "weekly_relative": 0.5, "monthly_relative": 1.1,
        "weekly_breadth": 75, "assets": 4, "regime": "Força persistente",
    }]
    two_d = terminal_us.build_sector_rotation_figure(sectors, "2d")
    three_d = terminal_us.build_sector_rotation_figure(sectors, "3d")
    assert list(two_d.data[0].x) == [1.1]
    assert list(three_d.data[0].z) == [75]
    with pytest.raises(ValueError):
        terminal_us.build_sector_rotation_figure(sectors, "other")


def _sec_company(symbol, revenue, income):
    asset = next(item for item in terminal_us.ASSET_UNIVERSE if item["symbol"] == symbol)
    years = [2023, 2024, 2025]
    history = {
        "revenue": [{"period_end": f"{year}-12-31", "value": value} for year, value in zip(years, revenue)],
        "net_income": [{"period_end": f"{year}-12-31", "value": value} for year, value in zip(years, income)],
    }
    return {"symbol": asset["symbol"], "annual_history": history}


def test_us_fundamental_screen_scores_only_companies_with_multi_year_data():
    payload = {"captured_at": "2026-06-01T00:00:00Z", "companies": [
        _sec_company("AAPL", [100, 110, 130], [20, 25, 32]),
        _sec_company("MSFT", [100, 105, 110], [20, 20, 21]),
        _sec_company("NVDA", [100, 140, 200], [20, 35, 60]),
    ]}
    result = terminal_us.build_us_fundamental_screen(payload)
    assert result["coverage"]["scored"] == 3
    assert result["rows"][0]["symbol"] in {"AAPL", "MSFT", "NVDA"}
    assert result["rows"][0]["latest_period"] == "2025-12-31"


def test_us_quality_quant_joins_sec_history_without_changing_existing_fundamental_screen():
    companies = []
    for symbol, factor in (("AAPL", 1.2), ("MSFT", 1.0), ("NVDA", 0.8)):
        company = _sec_company(symbol, [100, 110, 120], [15, 17, 20])
        company["annual_history"].update({
            "operating_cash_flow": [{"period_end": f"{year}-12-31", "value": value * factor} for year, value in zip((2023, 2024, 2025), (18, 20, 24))],
            "capex": [{"period_end": f"{year}-12-31", "value": -value} for year, value in zip((2023, 2024, 2025), (3, 4, 5))],
            "assets": [{"period_end": f"{year}-12-31", "value": value * 10} for year, value in zip((2023, 2024, 2025), (100, 110, 120))],
            "equity": [{"period_end": f"{year}-12-31", "value": value * 5} for year, value in zip((2023, 2024, 2025), (100, 110, 120))],
            "cash": [{"period_end": f"{year}-12-31", "value": 100} for year in (2023, 2024, 2025)],
            "current_debt": [{"period_end": f"{year}-12-31", "value": 50} for year in (2023, 2024, 2025)],
            "long_term_debt": [{"period_end": f"{year}-12-31", "value": 200} for year in (2023, 2024, 2025)],
        })
        companies.append(company)

    result = terminal_us.build_us_fundamental_quality_screen({"captured_at": "2026-06-01T00:00:00Z", "companies": companies})
    existing = terminal_us.build_us_fundamental_screen({"companies": companies})

    aapl = next(row for row in result["rows"] if row["symbol"] == "AAPL")
    assert aapl["quality_score"] is not None
    assert aapl["cash_conversion_x"] is not None
    assert result["source"].startswith("SEC EDGAR")
    assert existing["coverage"]["scored"] == 3


def test_graham_and_dcf_leave_missing_inputs_unpriced():
    payload = {"captured_at": "2026-06-01T00:00:00Z", "companies": [{
        "symbol": "AAPL",
        "annual_facts": {
            "eps": {"value": 6.0, "period_end": "2025-12-31"},
            "equity": {"value": 600.0, "period_end": "2025-12-31"},
            "shares": {"value": 100.0, "period_end": "2025-12-31"},
        },
        "annual_history": {
            "operating_cash_flow": [{"period_end": "2025-12-31", "value": 1000.0}],
            "capex": [{"period_end": "2025-12-31", "value": 100.0}],
            "cash": [{"period_end": "2025-12-31", "value": 200.0}],
            "current_debt": [{"period_end": "2025-12-31", "value": 50.0}],
            "long_term_debt": [{"period_end": "2025-12-31", "value": 150.0}],
            "shares": [{"period_end": "2025-12-31", "value": 100.0}],
        },
    }]}
    prices = [{"symbol": "AAPL", "price": 150.0}]
    graham = terminal_us.build_us_graham_screen(payload, prices)
    dcf = terminal_us.build_us_dcf_screen(payload, prices)
    assert graham["rows"][0]["graham_price"] == pytest.approx((22.5 * 6 * 6) ** 0.5)
    assert dcf["rows"][0]["dcf_price"] is not None
    assert terminal_us.build_us_dcf_screen({"companies": [{"symbol": "AAPL"}]}, prices)["rows"][0]["dcf_price"] is None
    bank_payload = {"companies": [dict(payload["companies"][0], symbol="JPM")]}
    bank_dcf = terminal_us.build_us_dcf_screen(bank_payload, [{"symbol": "JPM", "price": 250.0}])
    assert bank_dcf["rows"][0]["dcf_price"] is None
    assert "instituições financeiras" in bank_dcf["rows"][0]["status"]
    with pytest.raises(ValueError):
        terminal_us.build_us_dcf_screen(payload, prices, wacc_pct=2.0, terminal_growth_pct=2.5)
