import io
import zipfile
from datetime import date

import numpy as np
import pandas as pd
import pytest

from execution import terminal_b3, terminal_b3_fii as fii
from execution.terminal_b3_fii import build_fii_intelligence


def _frame(values, volumes=None):
    return pd.DataFrame({
        "Close": values,
        "Volume": volumes if volumes is not None else [1000] * len(values),
    }, index=pd.bdate_range("2026-01-01", periods=len(values)))


def test_fetch_ifix_constituents_parses_public_b3_portfolio(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "header": {"date": "30/12/26"},
                "results": [
                    {"cod": "HGLG11", "asset": "FII PATRIA LOG", "part": "5,015"},
                    {"cod": "KNRI11", "asset": "FII KINEA RI", "part": "1,250"},
                ],
            }

    monkeypatch.setattr(fii.requests, "get", lambda *args, **kwargs: Response())

    result = fii.fetch_ifix_constituents()

    assert result["source"] == "B3 · carteira teórica IFIX"
    assert result["date"] == "30/12/26"
    assert result["rows"][0]["ticker"] == "HGLG11.SA"
    assert result["rows"][0]["weight_pct"] == pytest.approx(5.015)


def test_fetch_ifix_constituents_uses_labeled_fallback_on_source_failure(monkeypatch):
    def fail(*args, **kwargs):
        raise fii.requests.Timeout("offline")

    monkeypatch.setattr(fii.requests, "get", fail)

    result = fii.fetch_ifix_constituents()

    assert result["rows"]
    assert result["source"].startswith("Cesta de contingência")
    assert result["note"]
    assert all(row["weight_pct"] is None for row in result["rows"])


def test_fetch_ifix_history_parses_official_monthly_daily_matrix(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [
                {"day": 29, "rateValue12": "3.608,42"},
                {"day": 30, "rateValue12": "3.639,01"},
            ]}

    monkeypatch.setattr(fii.requests, "get", lambda *args, **kwargs: Response())

    result = fii.fetch_ifix_history([2026])

    assert len(result) == 2
    assert result.loc[pd.Timestamp("2026-12-30"), "Close"] == pytest.approx(3639.01)


def test_fii_report_calculates_day_week_month_quarter_and_ifix_relative_returns():
    index = np.linspace(100, 110, 70)
    outperformer = np.linspace(100, 120, 70)
    laggard = np.linspace(100, 104, 70)
    universe = [
        {"symbol": "AAA11", "ticker": "AAA11.SA", "name": "Fundo A", "class": "FII", "weight_pct": 2.5},
        {"symbol": "BBB11", "ticker": "BBB11.SA", "name": "Fundo B", "class": "FII", "weight_pct": 1.0},
    ]
    result = fii.build_fii_report({
        "IFIX.SA": _frame(index),
        "AAA11.SA": _frame(outperformer, [2000] * 70),
        "BBB11.SA": _frame(laggard),
    }, universe, constituent_source="B3")

    first = result["rows"][0]
    assert first["return_1d"] == pytest.approx((outperformer[-1] / outperformer[-2] - 1) * 100)
    assert first["return_5d"] == pytest.approx((outperformer[-1] / outperformer[-6] - 1) * 100)
    assert first["relative_5d"] > 0
    assert result["benchmark"]["return_5d"] is not None
    assert result["coverage"] == {"available": 2, "aligned": 2, "universe": 2}
    assert result["weekly_relative"]["outperforming"] == 1
    assert first["volatility_21d_annualized"] is not None
    assert first["turnover_proxy_20d_brl"] is not None


def test_fii_report_does_not_invent_metrics_without_history():
    result = fii.build_fii_report({}, [{"symbol": "AAA11", "ticker": "AAA11.SA"}])

    assert result["rows"] == []
    assert result["benchmark"]["return_5d"] is None
    assert result["coverage"] == {"available": 0, "aligned": 0, "universe": 1}
    assert result["breadth"]["5d"] is None


def test_fii_returns_are_not_ranked_when_close_is_not_aligned_with_ifix():
    result = fii.build_fii_report({
        "IFIX.SA": _frame(np.linspace(100, 110, 70)),
        "AAA11.SA": _frame(np.linspace(100, 120, 69)),
    }, [{"symbol": "AAA11", "ticker": "AAA11.SA", "name": "Fundo A"}])

    assert result["coverage"] == {"available": 1, "aligned": 0, "universe": 1}
    assert result["rows"][0]["return_5d"] is None
    assert result["rows"][0]["relative_5d"] is None


def test_terminal_b3_download_integrates_fiis_and_official_ifix_history(monkeypatch):
    base = np.linspace(100, 120, 70)
    universe = [{"symbol": "AAA3", "ticker": "AAA3.SA", "name": "Ação", "class": "Ação", "sector": "Bancos"}]
    constituents = [{"symbol": "HGLG11", "ticker": "HGLG11.SA", "name": "FII Logística", "class": "FII", "sector": "FII · IFIX", "weight_pct": 3.0}]
    monkeypatch.setattr(terminal_b3, "ASSET_UNIVERSE", universe)
    monkeypatch.setattr(terminal_b3, "fetch_ifix_constituents", lambda: {"rows": constituents, "source": "B3", "date": "30/12/26"})
    monkeypatch.setattr(terminal_b3, "fetch_ifix_history", lambda: _frame(base * 1.01))

    def fake_download(tickers, **kwargs):
        symbols = tickers if isinstance(tickers, list) else [tickers]
        values = {
            symbol: _frame(base * np.linspace(1, 1.1, len(base)) if symbol == "HGLG11.SA" else base)
            for symbol in symbols
        }
        return pd.concat(values, axis=1)

    monkeypatch.setattr(terminal_b3.yf, "download", fake_download)

    report = terminal_b3.download_terminal_b3_history()

    assert report["fiis"]["coverage"] == {"available": 1, "aligned": 1, "universe": 1}
    assert report["fiis"]["benchmark_source"] == "B3 · histórico diário oficial do IFIX"
    assert report["fiis"]["rows"][0]["symbol"] == "HGLG11"
    assert report["fiis"]["rows"][0]["relative_5d"] > 0


def test_fii_intelligence_explains_breadth_and_relative_strength():
    result = build_fii_intelligence({
        "rows": [
            {"symbol": "AAA11", "return_5d": 2, "relative_5d": 1},
            {"symbol": "BBB11", "return_5d": 1, "relative_5d": 0.5},
            {"symbol": "CCC11", "return_5d": -0.1, "relative_5d": -0.6},
        ],
        "breadth": {"5d": 66.7},
        "median_return": {"5d": 1},
        "benchmark": {"return_5d": 0.4},
        "weekly_relative": {"median_pp": 0.5},
    })

    assert result["headline"] == "Avanço semanal disseminado, com IFIX positivo"
    assert result["relative_leaders"][0]["symbol"] == "AAA11"
    assert result["relative_laggards"][0]["symbol"] == "CCC11"


def _cvm_monthly_fixture(month_count=13):
    periods = pd.period_range("2025-01", periods=month_count, freq="M")
    complement = [{
        "CNPJ_Fundo_Classe": "12.345.678/0001-90",
        "Data_Referencia": period.start_time.strftime("%Y-%m-%d"),
        "Versao": "1",
        "Valor_Patrimonial_Cotas": "100.0",
        "Percentual_Dividend_Yield_Mes": "0.01",
    } for period in periods]
    general = [{
        "CNPJ_Fundo_Classe": "12.345.678/0001-90",
        "Data_Referencia": period.start_time.strftime("%Y-%m-%d"),
        "Versao": "1",
        "Data_Entrega": "2026-02-05",
    } for period in periods]
    return complement, general


def test_fii_cvm_monthly_yield_reconstructs_distribution_and_market_yield():
    complement, general = _cvm_monthly_fixture()
    fundamental = fii.build_fii_fundamental_rows([{
        "ticker": "TEST11", "cnpj": "12.345.678/0001-90", "classe": "fii", "setor": "Papel",
    }], complement, general)[0]
    result = fii.build_fii_valuation_screen({
        "universe_rows": [{"symbol": "TEST11", "ticker": "TEST11.SA", "name": "Teste", "sector": "Papel"}],
        "rows": [{"symbol": "TEST11", "price": 80.0, "date": "2026-02-09", "turnover_proxy_20d_brl": 250_000}],
    }, {"rows": [fundamental], "status": "ok"}, as_of=date(2026, 2, 10))

    row = result["rows"][0]
    assert fundamental["distribution_12m_per_share"] == pytest.approx(12.0)
    assert row["pvp"] == pytest.approx(0.8)
    assert row["dy_12m_market_pct"] == pytest.approx(15.0)
    assert row["eligible"] is True
    assert row["screening"] == "Atende aos filtros"


def test_fii_screen_marks_incomplete_ttm_as_review_not_candidate():
    complement, general = _cvm_monthly_fixture(month_count=12)
    fundamental = fii.build_fii_fundamental_rows([{
        "ticker": "TEST11", "cnpj": "12.345.678/0001-90", "classe": "fii",
    }], complement, general)[0]
    result = fii.build_fii_valuation_screen({
        "universe_rows": [{"symbol": "TEST11", "ticker": "TEST11.SA"}],
        "rows": [{"symbol": "TEST11", "price": 80.0, "turnover_proxy_20d_brl": 250_000}],
    }, {"rows": [fundamental]}, as_of=date(2026, 2, 10))

    assert fundamental["distribution_12m_complete"] is False
    assert result["rows"][0]["eligible"] is False
    assert result["rows"][0]["screening"] == "Revisar dados"


def test_fii_screen_marks_old_cvm_submission_for_review():
    complement, general = _cvm_monthly_fixture()
    fundamental = fii.build_fii_fundamental_rows([{
        "ticker": "TEST11", "cnpj": "12.345.678/0001-90", "classe": "fii",
    }], complement, general)[0]
    report = {
        "universe_rows": [{"symbol": "TEST11", "ticker": "TEST11.SA"}],
        "rows": [{"symbol": "TEST11", "price": 80.0, "turnover_proxy_20d_brl": 250_000}],
    }

    result = fii.build_fii_valuation_screen(
        report, {"rows": [fundamental]}, as_of=date(2026, 6, 1),
    )

    assert result["rows"][0]["data_quality"] == "Informe CVM antigo (116 dias)"
    assert result["rows"][0]["eligible"] is False


def test_fetch_fii_fundamentals_reads_public_cvm_archives(monkeypatch):
    complement, general = _cvm_monthly_fixture()
    complement_csv = pd.DataFrame(complement).to_csv(index=False, sep=";").encode()
    general_csv = pd.DataFrame(general).to_csv(index=False, sep=";").encode()
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w") as archive:
        archive.writestr("inf_mensal_fii_complemento_2026.csv", complement_csv)
        archive.writestr("inf_mensal_fii_geral_2026.csv", general_csv)
    archive_bytes = archive_buffer.getvalue()

    class Response:
        def __init__(self, content):
            self.content = content

        def raise_for_status(self):
            return None

    def fake_get(url, **kwargs):
        if url == fii.FII_CROSSWALK_URL:
            return Response(b"ticker,nome,cnpj,classe,setor\nTEST11,Teste,12.345.678/0001-90,fii,Papel\n")
        return Response(archive_bytes)

    monkeypatch.setattr(fii.requests, "get", fake_get)
    result = fii.fetch_fii_fundamentals([2026])

    assert result["status"] == "ok"
    assert result["loaded_years"] == [2026]
    assert result["rows"][0]["symbol"] == "TEST11"
    assert result["rows"][0]["distribution_12m_complete"] is True
