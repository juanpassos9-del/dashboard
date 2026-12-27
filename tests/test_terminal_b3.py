import numpy as np
import pandas as pd
import pytest

from execution import terminal_b3


def _frame(values, volumes=None):
    index = pd.bdate_range("2026-08-01", periods=len(values))
    return pd.DataFrame({
        "Close": values,
        "Volume": volumes if volumes is not None else [1000] * len(values),
    }, index=index)


def test_report_calculates_five_and_twenty_one_session_returns(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
        {"symbol": "BBB11", "ticker": "BBB11.SA", "name": "B", "class": "ETF", "sector": "Índice amplo"},
    ])
    frames = {
        "AAA3.SA": _frame(np.arange(100, 130, dtype=float)),
        "BBB11.SA": _frame(np.arange(100, 130, dtype=float) * 1.01),
        terminal_b3.BENCHMARK_TICKER: _frame(np.arange(100, 130, dtype=float)),
    }

    report = terminal_b3.build_terminal_b3_report(frames)

    stock = next(row for row in report["rows"] if row["symbol"] == "AAA3")
    assert stock["return_5d"] == pytest.approx((129 / 124 - 1) * 100)
    assert stock["return_21d"] == pytest.approx((129 / 108 - 1) * 100)
    assert stock["relative_5d"] == pytest.approx(0)
    assert report["sectors"][0]["weekly_breadth"] == 100
    assert report["coverage"] == {"available": 2, "universe": 2}


def test_report_skips_missing_assets_and_marks_unavailable_periods(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
        {"symbol": "MISS3", "ticker": "MISS3.SA", "name": "Missing", "class": "Ação", "sector": "Bancos"},
    ])
    report = terminal_b3.build_terminal_b3_report({
        "AAA3.SA": _frame([100, 101, 102]),
        terminal_b3.BENCHMARK_TICKER: _frame([100, 100, 100]),
    })

    assert report["coverage"] == {"available": 1, "universe": 2}
    assert report["missing_assets"] == ["MISS3"]
    assert report["rows"][0]["return_5d"] is None
    assert report["sectors"][0]["weekly"] is None
    assert terminal_b3.market_read(report)[0].startswith("Na semana") is False


def test_volume_ratio_compares_latest_with_previous_twenty_sessions(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
    ])
    volumes = [100] * 29 + [300]
    report = terminal_b3.build_terminal_b3_report({
        "AAA3.SA": _frame(np.arange(100, 130, dtype=float), volumes),
        terminal_b3.BENCHMARK_TICKER: _frame(np.arange(100, 130, dtype=float)),
    })

    assert report["rows"][0]["volume_ratio"] == pytest.approx(3)


def test_report_adds_aligned_trend_and_volume_confirmation(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
    ])
    values = np.arange(100, 160, dtype=float)
    volumes = [100] * 59 + [200]
    report = terminal_b3.build_terminal_b3_report({
        "AAA3.SA": _frame(values, volumes),
        terminal_b3.BENCHMARK_TICKER: _frame(values),
    })

    row = report["rows"][0]
    assert row["trend"] == "Alta alinhada"
    assert row["volume_ratio"] == pytest.approx(2)
    assert row["volume_signal"] == "Confirma alta"


def test_sector_rotation_chart_switches_between_2d_and_3d_with_breadth_axis():
    sectors = [{
        "sector": "Bancos",
        "weekly": 1.2,
        "monthly": 3.4,
        "weekly_relative": 0.7,
        "monthly_relative": 1.1,
        "weekly_breadth": 75,
        "observations_5d": 3,
        "assets": 4,
        "weekly_leader_share": 62,
        "regime": "Força persistente",
    }]

    figure_2d = terminal_b3.build_sector_rotation_figure(sectors, mode="2d")
    figure_3d = terminal_b3.build_sector_rotation_figure(sectors, mode="3d")

    assert list(figure_2d.data[0].x) == [1.1]
    assert list(figure_2d.data[0].y) == [0.7]
    assert list(figure_3d.data[0].z) == [75]
    assert "21 pregões" in figure_3d.layout.scene.xaxis.title.text
    assert "5 pregões" in figure_3d.layout.scene.yaxis.title.text
    assert figure_3d.layout.scene.zaxis.title.text == "Ações positivas · 5 pregões (%)"


def test_asset_strength_chart_filters_incomplete_rows_and_caps_volume_bubbles():
    rows = [
        {"symbol": "AAA3", "name": "A", "class": "Ação", "sector": "Bancos", "relative_5d": 1, "relative_21d": 2, "return_5d": 1, "return_21d": 2, "volume_ratio": None, "trend": "Alta alinhada"},
        {"symbol": "BBB11", "name": "B", "class": "ETF", "sector": "Índice", "relative_5d": -1, "relative_21d": -2, "return_5d": -1, "return_21d": -2, "volume_ratio": 8, "trend": "Baixa alinhada"},
        {"symbol": "MISS", "name": "Sem base", "class": "Ação", "sector": "Bancos", "relative_5d": None, "relative_21d": 1},
    ]

    figure = terminal_b3.build_asset_strength_figure(rows)

    assert len(figure.data[0].x) == 1
    assert list(figure.data[0].marker.size) == [17]
    assert len(figure.data[1].x) == 1
    assert list(figure.data[1].marker.size) == [24.5]


def test_sector_regime_and_winner_concentration_are_reported(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
        {"symbol": "BBB3", "ticker": "BBB3.SA", "name": "B", "class": "Ação", "sector": "Bancos"},
    ])
    base = np.full(30, 100.0)
    base[-22] = 120
    leader = base.copy()
    leader[-1] = 110
    laggard = base.copy()
    laggard[-1] = 95
    report = terminal_b3.build_terminal_b3_report({
        "AAA3.SA": _frame(leader),
        "BBB3.SA": _frame(laggard),
        terminal_b3.BENCHMARK_TICKER: _frame(base),
    })

    sector = report["sectors"][0]
    assert sector["weekly_breadth"] == pytest.approx(50)
    assert sector["weekly_leader_share"] == pytest.approx(100)
    assert sector["regime"] == "Recuperação de curto prazo"
    assert sector["observations_5d"] == 2
    assert sector["weekly_participation"] == "Mista"
    assert report["market_breadth"]["weekly_leader_share"] == pytest.approx(100)


def test_macro_context_uses_existing_global_and_foreign_flow_observations():
    context = terminal_b3.build_macro_context(
        {"categories": {"FX": [{"symbol": "DX-Y.NYB", "change": 0.4, "source": "Yahoo", "source_timestamp": "10:00"}, {"symbol": "BRL=X", "change": -0.3}, {"symbol": "BZ=F", "change": 1.2}]}},
        {"regime": "Curva DI abrindo", "avg_change": 0.1},
        {"records": [{"date": "2026-10-10", "foreigners": 15000}, {"date": "2026-10-09", "foreigners": -5000}]},
    )

    assert context["quotes"]["DXY"]["change"] == pytest.approx(0.4)
    assert context["quotes"]["USD/BRL"]["change"] == pytest.approx(-0.3)
    assert context["quotes"]["Brent"]["change"] == pytest.approx(1.2)
    assert context["di_regime"] == "Curva DI abrindo"
    assert context["flow_5d_millions"] == pytest.approx(10)
    assert context["flow_observations"] == 2


def test_profit_price_series_prefers_consolidated_dre_and_aligns_last_close():
    income_rows = [
        {"endDate": "2022-12-31", "netIncome": 900, "totalRevenue": 3000, "consolidationType": "individual"},
        {"endDate": "2022-12-31", "netIncome": 1000, "totalRevenue": 5000, "consolidationType": "consolidated"},
        {"endDate": "2023-12-31", "netIncome": 1200, "totalRevenue": 6000, "consolidationType": "consolidated"},
    ]
    prices = pd.DataFrame(
        {"Close": [10.0, 12.0, 13.0]},
        index=pd.to_datetime(["2022-12-30", "2023-12-29", "2024-01-02"]),
    )

    result = terminal_b3.build_profit_price_series(income_rows, prices, period="annual")

    assert result["consolidation"] == "consolidated"
    assert len(result["rows"]) == 2
    assert result["rows"][0]["net_income"] == 1000
    assert result["rows"][0]["price"] == 10
    assert result["rows"][0]["price_date"] == "2022-12-30"
    assert result["rows"][1]["net_income_yoy"] == pytest.approx(20)
    assert result["rows"][1]["net_margin"] == pytest.approx(20)


def test_quarterly_profit_growth_compares_same_calendar_quarter():
    income_rows = [
        {"endDate": "2024-03-31", "netIncome": 100},
        {"endDate": "2024-06-30", "netIncome": 150},
        {"endDate": "2025-03-31", "netIncome": 125},
    ]

    result = terminal_b3.build_profit_price_series(income_rows, pd.DataFrame(), period="quarterly")

    rows = result["rows"]
    assert rows[0]["net_income_yoy"] is None
    assert rows[2]["net_income_yoy"] == pytest.approx(25)
    assert rows[0]["price"] is None


