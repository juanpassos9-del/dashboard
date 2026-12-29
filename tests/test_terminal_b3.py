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


def _annual_dre(incomes, revenues, start_year=2023):
    return [
        {
            "endDate": f"{start_year + index}-12-31",
            "netIncome": income,
            "totalRevenue": revenue,
            "consolidationType": "consolidated",
        }
        for index, (income, revenue) in enumerate(zip(incomes, revenues))
    ]


def test_fundamental_screen_ranks_dre_factors_and_explains_top_company():
    observations = [
        {"asset": {"symbol": "AAA3", "name": "Alpha", "sector": "Bancos"}, "rows": _annual_dre([100, 150, 220], [1000, 1100, 1200]), "source": "Yahoo"},
        {"asset": {"symbol": "BBB3", "name": "Beta", "sector": "Bancos"}, "rows": _annual_dre([100, 110, 115], [1000, 1080, 1150]), "source": "Brapi"},
        {"asset": {"symbol": "CCC3", "name": "Gamma", "sector": "Bancos"}, "rows": _annual_dre([120, 90, 80], [1000, 950, 930]), "source": "Yahoo"},
    ]

    result = terminal_b3.build_fundamental_screen(observations, as_of="2026-12-27")

    leader = result["rows"][0]
    assert leader["symbol"] == "AAA3"
    assert leader["score"] == pytest.approx(leader["quality_score"] * 0.40 + leader["growth_score"] * 0.35 + leader["trajectory_score"] * 0.25)
    assert leader["classification"] == "Fundamentos fortes"
    assert leader["comparison_basis"] == "Setor"
    assert leader["income_growth_yoy"] == pytest.approx((220 / 150 - 1) * 100)
    assert leader["annual_history"][-1]["revenue"] == 1200
    assert leader["annual_history"][-1]["net_income"] == 220
    assert "Lucro" in " ".join(leader["drivers"])
    assert result["coverage"] == {"available": 3, "universe": 3}


def test_fundamental_screen_handles_turnarounds_losses_and_small_coverage():
    assert terminal_b3._earnings_change_index(50, -50) == 100
    assert terminal_b3._earnings_change_index(-50, 50) == 0
    assert terminal_b3._earnings_change_index(-50, -100) == 75
    assert terminal_b3._earnings_change_index(-50, 0) == 0

    result = terminal_b3.build_fundamental_screen([
        {"asset": {"symbol": "AAA3", "sector": "Bancos"}, "rows": _annual_dre([10, 20, 30], [100, 120, 140])},
        {"asset": {"symbol": "BBB3", "sector": "Bancos"}, "rows": _annual_dre([10, 20], [100, 120])},
    ], as_of="2026-12-27")

    by_symbol = {row["symbol"]: row for row in result["rows"]}
    assert by_symbol["AAA3"]["score"] is None
    assert by_symbol["AAA3"]["classification"] == "Cobertura insuficiente"
    assert by_symbol["BBB3"]["classification"] == "Histórico curto"


def test_fundamental_screen_flags_stale_period_and_negative_latest_profit():
    result = terminal_b3.build_fundamental_screen([
        {"asset": {"symbol": "OLD3", "sector": "Bancos"}, "rows": _annual_dre([10, 15, 20], [100, 120, 140], start_year=2020)},
        {"asset": {"symbol": "LOSS3", "sector": "Bancos"}, "rows": _annual_dre([20, 10, -5], [100, 100, 90])},
        {"asset": {"symbol": "GOOD3", "sector": "Bancos"}, "rows": _annual_dre([10, 15, 20], [100, 120, 140])},
    ], as_of="2026-12-27")

    by_symbol = {row["symbol"]: row for row in result["rows"]}
    assert by_symbol["OLD3"]["classification"] == "DRE desatualizada"
    assert by_symbol["LOSS3"]["classification"] == "Lucro negativo"
    assert by_symbol["LOSS3"]["score"] is None
    assert by_symbol["GOOD3"]["classification"] == "Cobertura insuficiente"


def test_fundamental_download_only_requests_annual_dre_for_operating_stocks(monkeypatch):
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", [
        {"symbol": "AAA3", "ticker": "AAA3.SA", "name": "A", "class": "Ação", "sector": "Bancos"},
        {"symbol": "BBB3", "ticker": "BBB3.SA", "name": "B", "class": "Ação", "sector": "Bancos"},
        {"symbol": "CCC3", "ticker": "CCC3.SA", "name": "C", "class": "Ação", "sector": "Bancos"},
        {"symbol": "ETF11", "ticker": "ETF11.SA", "name": "ETF", "class": "ETF", "sector": "Índice"},
    ])
    calls = []

    def fake_fetch(symbol, ticker, period, api_key):
        calls.append((symbol, period, api_key))
        return _annual_dre([10, 15, 20], [100, 120, 140]), "Yahoo", None

    monkeypatch.setattr(terminal_b3, "fetch_income_statement", fake_fetch)
    result = terminal_b3.download_fundamental_screen("test-key", as_of="2026-12-27")

    assert calls == [("AAA3", "annual", "test-key"), ("BBB3", "annual", "test-key"), ("CCC3", "annual", "test-key")]
    assert result["coverage"] == {"available": 3, "universe": 3}
    assert result["sources"] == ["Yahoo"]


def test_brapi_valuation_parser_reads_eps_book_value_and_implied_last_close():
    result = terminal_b3._valuation_fields_from_brapi("WEGE3", {
        "requestedAt": "2026-12-27T10:00:00Z",
        "results": [{
            "requestedSymbol": "WEGE3",
            "data": {"trailingEps": 1.5, "bookValue": 4.2, "marketCap": 4200, "sharesOutstanding": 1000, "mostRecentQuarter": "2026-09-30"},
        }],
    })

    assert result["eps"] == pytest.approx(1.5)
    assert result["bvps"] == pytest.approx(4.2)
    assert result["price"] == pytest.approx(4.2)
    assert result["reference_period"] == "2026-09-30"


def test_graham_valuation_calculates_price_ceiling_discount_and_relative_score():
    observations = [
        {"asset": {"symbol": "AAA3", "name": "Alpha", "sector": "Bancos"}, "eps": 4, "bvps": 20, "price": 30, "source": "Brapi"},
        {"asset": {"symbol": "BBB3", "name": "Beta", "sector": "Bancos"}, "eps": 2, "bvps": 10, "price": 30, "source": "Yahoo"},
        {"asset": {"symbol": "CCC3", "name": "Gamma", "sector": "Bancos"}, "eps": 3, "bvps": 12, "price": 24, "source": "Yahoo"},
    ]

    result = terminal_b3.build_graham_valuation_screen(observations)

    leader = result["rows"][0]
    assert leader["symbol"] == "AAA3"
    assert leader["graham_price"] == pytest.approx((22.5 * 4 * 20) ** 0.5)
    assert leader["graham_discount_pct"] == pytest.approx((1 - 30 / (22.5 * 4 * 20) ** 0.5) * 100)
    assert leader["pe"] == pytest.approx(7.5)
    assert leader["pb"] == pytest.approx(1.5)
    assert leader["graham_status"] == "Preço abaixo do Graham"
    assert leader["valuation_score"] == pytest.approx(83.3333333)
    assert result["coverage"] == {"graham": 3, "universe": 3, "scored": 3}


def test_graham_valuation_does_not_fabricate_when_inputs_are_nonpositive_or_missing():
    result = terminal_b3.build_graham_valuation_screen([
        {"asset": {"symbol": "LOSS3", "sector": "Bancos"}, "eps": -1, "bvps": 10, "price": 8},
        {"asset": {"symbol": "NOBV3", "sector": "Bancos"}, "eps": 2, "bvps": -5, "price": 8},
        {"asset": {"symbol": "MISS3", "sector": "Bancos"}, "eps": None, "bvps": 10, "price": 8},
    ])

    by_symbol = {row["symbol"]: row for row in result["rows"]}
    assert by_symbol["LOSS3"]["graham_price"] is None
    assert by_symbol["LOSS3"]["graham_status"] == "LPA não positivo"
    assert by_symbol["NOBV3"]["graham_price"] is None
    assert by_symbol["NOBV3"]["graham_status"] == "VPA não positivo"
    assert by_symbol["MISS3"]["graham_status"] == "LPA/VPA indisponível"
    assert all(row["valuation_score"] is None for row in result["rows"])


def test_b3_quality_quant_joins_dre_and_cvm_history():
    symbols = ["PETR4", "PRIO3", "RECV3"]
    dre_rows = []
    cvm_rows = []
    for index, symbol in enumerate(symbols):
        dre_rows.append({
            "symbol": symbol,
            "annual_history": [
                {"period_end": "2024-12-31", "revenue": 100 - index * 10, "net_income": 10 - index * 2},
                {"period_end": "2025-12-31", "revenue": 120 - index * 10, "net_income": 14 - index * 2},
            ],
        })
        cvm_rows.append({
            "symbol": symbol,
            "history": [
                {"year": 2024, "operating_cash_flow": 13 - index * 2, "capex_cash_flow": -2, "fcf_proxy": 11 - index * 2,
                 "assets": 100, "equity": 50, "debt": 20 + index * 5, "cash": 5, "net_debt": 15 + index * 5},
                {"year": 2025, "operating_cash_flow": 17 - index * 2, "capex_cash_flow": -3, "fcf_proxy": 14 - index * 2,
                 "assets": 110, "equity": 55, "debt": 22 + index * 5, "cash": 6, "net_debt": 16 + index * 5},
            ],
        })

    result = terminal_b3.build_b3_fundamental_quality_screen({"rows": dre_rows}, {"rows": cvm_rows})
    petrol = next(row for row in result["rows"] if row["symbol"] == "PETR4")

    assert petrol["quality_score"] is not None
    assert petrol["fcf"] == pytest.approx(14)
    assert petrol["roa_pct"] is not None
    assert result["coverage"]["scored"] == 3


def test_valuation_input_uses_public_brapi_for_free_symbols_and_yahoo_fallback(monkeypatch):
    calls = []

    class FakeTicker:
        def __init__(self, ticker):
            self.ticker = ticker

        @property
        def info(self):
            return {"trailingEps": 2, "bookValue": 5, "currentPrice": 11}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"requestedAt": "2026-12-27T10:00:00Z", "results": [{"requestedSymbol": "PETR4", "data": {"trailingEps": 3, "bookValue": 9, "marketCap": 100, "sharesOutstanding": 10}}]}

    monkeypatch.setattr(terminal_b3.requests, "get", lambda *args, **kwargs: (calls.append(kwargs) or FakeResponse()))
    monkeypatch.setattr(terminal_b3.yf, "Ticker", FakeTicker)

    brapi = terminal_b3.fetch_valuation_inputs({"symbol": "PETR4", "ticker": "PETR4.SA"})
    yahoo = terminal_b3.fetch_valuation_inputs({"symbol": "WEGE3", "ticker": "WEGE3.SA"})

    assert brapi["source"] == "Brapi · estatísticas públicas"
    assert brapi["price"] == pytest.approx(10)
    assert yahoo["source"] == "Yahoo Finance · estatísticas"
    assert yahoo["eps"] == 2
    assert len(calls) == 1
    assert "headers" not in calls[0]


