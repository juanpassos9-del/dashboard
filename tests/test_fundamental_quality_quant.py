import pytest

from execution.fundamental_quality_quant import build_fundamental_quality_screen


def _company(symbol, sector, *, revenue, income, cfo, capex, assets, equity, debt, cash):
    return {
        "asset": {"symbol": symbol, "name": symbol, "sector": sector},
        "history": [
            {
                "year": 2024, "revenue": revenue * 0.8, "net_income": income * 0.7,
                "operating_cash_flow": cfo * 0.7, "capex": -abs(capex),
                "assets": assets * 0.9, "equity": equity * 0.9,
                "debt": debt, "cash": cash,
            },
            {
                "year": 2025, "revenue": revenue, "net_income": income,
                "operating_cash_flow": cfo, "capex": -abs(capex),
                "assets": assets, "equity": equity,
                "debt": debt, "cash": cash,
            },
        ],
    }


def test_quality_quant_calculates_cash_returns_growth_and_peer_scores():
    result = build_fundamental_quality_screen([
        _company("AAA", "Technology", revenue=120, income=15, cfo=16, capex=2, assets=120, equity=60, debt=20, cash=10),
        _company("BBB", "Technology", revenue=105, income=10, cfo=9, capex=3, assets=140, equity=55, debt=40, cash=8),
        _company("CCC", "Technology", revenue=90, income=5, cfo=4, capex=4, assets=130, equity=45, debt=55, cash=5),
    ])

    leader = next(row for row in result["rows"] if row["symbol"] == "AAA")
    assert leader["fcf"] == pytest.approx(14)
    assert leader["cash_conversion_x"] == pytest.approx(16 / 15)
    assert leader["fcf_margin_pct"] == pytest.approx(14 / 120 * 100)
    assert leader["roa_pct"] == pytest.approx(15 / 114 * 100)
    assert leader["roe_pct"] == pytest.approx(15 / 57 * 100)
    assert leader["quality_score"] is not None
    assert leader["comparison_basis"] == "Setor"
    assert result["coverage"]["scored"] == 3


def test_quality_quant_keeps_missing_metrics_unscored_and_uses_bank_capital_proxy():
    result = build_fundamental_quality_screen([
        _company("BKA", "Bancos", revenue=100, income=10, cfo=12, capex=1, assets=100, equity=12, debt=60, cash=30),
        _company("BKB", "Bancos", revenue=110, income=11, cfo=10, capex=1, assets=100, equity=10, debt=70, cash=25),
        _company("BKC", "Bancos", revenue=90, income=9, cfo=8, capex=2, assets=100, equity=8, debt=75, cash=20),
        {"asset": {"symbol": "MISS", "sector": "Technology"}, "history": [{"year": 2025, "revenue": 100}]},
    ])

    bank = next(row for row in result["rows"] if row["symbol"] == "BKA")
    missing = next(row for row in result["rows"] if row["symbol"] == "MISS")
    assert bank["equity_to_assets_pct"] == pytest.approx(12)
    assert bank["balance_score"] is not None
    assert bank["net_debt_to_equity_x"] is None
    assert missing["quality_score"] is None
    assert missing["classification"] == "Cobertura insuficiente"
