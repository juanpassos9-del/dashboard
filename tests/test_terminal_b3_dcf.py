import io
import zipfile

import pandas as pd
import pytest

from execution import terminal_b3_dcf as dcf


def _archive(year, cash_rows, *, assets=None, liabilities=None, capital=None):
    files = {
        f"dfp_cia_aberta_DFC_MI_con_{year}.csv": pd.DataFrame(cash_rows).to_csv(index=False, sep=";"),
        f"dfp_cia_aberta_DFC_MD_con_{year}.csv": pd.DataFrame(cash_rows).to_csv(index=False, sep=";"),
        f"dfp_cia_aberta_BPA_con_{year}.csv": pd.DataFrame(assets or []).to_csv(index=False, sep=";"),
        f"dfp_cia_aberta_BPP_con_{year}.csv": pd.DataFrame(liabilities or []).to_csv(index=False, sep=";"),
        f"dfp_cia_aberta_composicao_capital_{year}.csv": pd.DataFrame(capital or []).to_csv(index=False, sep=";"),
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content.encode("utf-8"))
    data.seek(0)
    return zipfile.ZipFile(data)


def _cash_row(year, order, account, value, version=1):
    return {
        "CD_CVM": 5410,
        "DT_REFER": f"{year}-12-31",
        "VERSAO": version,
        "ORDEM_EXERC": order,
        "DT_FIM_EXERC": f"{year}-12-31",
        "CD_CONTA": account,
        "DS_CONTA": "Teste",
        "VL_CONTA": value,
        "ESCALA_MOEDA": "MIL",
    }


def test_cvm_loader_normalizes_fcfe_proxy_shares_and_net_debt(monkeypatch):
    current_year = 2025
    current = _archive(current_year, [
        _cash_row(2025, "ULTIMO", "6.01", 100_000),
        _cash_row(2025, "ULTIMO", "6.02.01", -20_000),
        _cash_row(2025, "PENULTIMO", "6.01", 80_000),
        _cash_row(2025, "PENULTIMO", "6.02.01", -15_000),
    ],
        assets=[
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2025-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2025-12-31", "CD_CONTA": "1", "DS_CONTA": "Ativo total", "VL_CONTA": 100_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2025-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2025-12-31", "CD_CONTA": "1.01.01", "DS_CONTA": "Caixa", "VL_CONTA": 5_000, "ESCALA_MOEDA": "MIL"},
        ],
        liabilities=[
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2025-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2025-12-31", "CD_CONTA": "2.03", "DS_CONTA": "Patrimônio líquido", "VL_CONTA": 50_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2025-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2025-12-31", "CD_CONTA": "2.01.04", "DS_CONTA": "Dívida CP", "VL_CONTA": 10_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2025-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2025-12-31", "CD_CONTA": "2.02.01", "DS_CONTA": "Dívida LP", "VL_CONTA": 40_000, "ESCALA_MOEDA": "MIL"},
        ],
        capital=[{
            "CNPJ_CIA": "00000000000191", "DT_REFER": "2025-12-31", "VERSAO": 1,
            "QT_ACAO_ORDIN_CAP_INTEGR": 100_000_000,
            "QT_ACAO_PREF_CAP_INTEGR": 0,
            "QT_ACAO_TOTAL_CAP_INTEGR": 100_000_000,
            "QT_ACAO_ORDIN_TESOURO": 2_000_000,
            "QT_ACAO_PREF_TESOURO": 0,
            "QT_ACAO_TOTAL_TESOURO": 2_000_000,
        }],
    )
    prior = _archive(2024, [
        _cash_row(2024, "ULTIMO", "6.01", 90_000),
        _cash_row(2024, "ULTIMO", "6.02.01", -18_000),
        _cash_row(2023, "PENULTIMO", "6.01", 70_000),
        _cash_row(2023, "PENULTIMO", "6.02.01", -10_000),
    ],
        assets=[
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2024-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2024-12-31", "CD_CONTA": "1", "DS_CONTA": "Ativo total", "VL_CONTA": 90_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2024-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2024-12-31", "CD_CONTA": "1.01.01", "DS_CONTA": "Caixa", "VL_CONTA": 4_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2023-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2023-12-31", "CD_CONTA": "1", "DS_CONTA": "Ativo total", "VL_CONTA": 80_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2023-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2023-12-31", "CD_CONTA": "1.01.01", "DS_CONTA": "Caixa", "VL_CONTA": 3_000, "ESCALA_MOEDA": "MIL"},
        ],
        liabilities=[
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2024-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2024-12-31", "CD_CONTA": "2.03", "DS_CONTA": "Patrimônio líquido", "VL_CONTA": 45_000, "ESCALA_MOEDA": "MIL"},
            {"CNPJ_CIA": "00.000.000/0001-91", "CD_CVM": 5410, "DT_REFER": "2023-12-31", "VERSAO": 1, "DT_FIM_EXERC": "2023-12-31", "CD_CONTA": "2.03", "DS_CONTA": "Patrimônio líquido", "VL_CONTA": 40_000, "ESCALA_MOEDA": "MIL"},
        ],
    )
    monkeypatch.setattr(dcf, "_download_archive", lambda year: current if year == 2025 else prior)

    result = dcf.download_dcf_input_screen([
        {"symbol": "WEGE3", "ticker": "WEGE3.SA", "name": "WEG", "class": "Ação", "sector": "Indústria"}
    ], latest_full_year=2025)

    row = result["rows"][0]
    assert [item["year"] for item in row["history"]] == [2025, 2024, 2023]
    assert row["history"][0]["fcf_proxy"] == pytest.approx(80_000_000)
    assert row["shares_outstanding"] == 98_000_000
    assert row["net_debt"] == pytest.approx(45_000_000)
    assert row["balance_history"][-1]["assets"] == pytest.approx(100_000_000)
    assert row["balance_history"][-1]["equity"] == pytest.approx(50_000_000)
    assert row["history"][0]["assets"] == pytest.approx(100_000_000)
    assert row["eligible"] is True


def test_dcf_scenario_calculates_fcfe_proxy_without_double_subtracting_debt():
    result = dcf.calculate_dcf_scenario(
        [{"year": 2025, "fcf_proxy": 100_000_000}], 100_000_000,
        cost_of_equity_pct=15, forecast_growth_pct=0, terminal_growth_pct=3,
    )
    assert result["value_per_share"] > 0
    assert result["status"] == "Cenário calculado · FCFE proxy"


def test_dcf_keeps_equity_value_when_share_count_is_not_verified():
    result = dcf.calculate_dcf_scenario(
        [{"year": 2025, "fcf_proxy": 100_000_000}], None,
        cost_of_equity_pct=15, forecast_growth_pct=0, terminal_growth_pct=3,
    )

    assert result["equity_value"] > 0
    assert result["value_per_share"] is None
    assert result["status"] == "Equity calculado · faltam ações em circulação"


def test_dcf_refuses_nonpositive_fcf_and_terminal_growth_at_or_above_ke():
    history = [{"year": 2025, "fcf_proxy": 100_000_000}]
    negative = dcf.calculate_dcf_scenario(
        [{"year": 2025, "fcf_proxy": -1}], 100,
        cost_of_equity_pct=15, forecast_growth_pct=0, terminal_growth_pct=3,
    )
    invalid = dcf.calculate_dcf_scenario(
        history, 100, cost_of_equity_pct=10, forecast_growth_pct=0, terminal_growth_pct=10,
    )
    assert negative["value_per_share"] is None
    assert negative["status"] == "FCF base não positivo"
    assert invalid["value_per_share"] is None
    assert "Ke precisa superar g terminal" in invalid["status"]


def test_dcf_sensitivity_returns_empty_cells_when_ke_does_not_exceed_terminal_growth():
    sensitivity = dcf.build_dcf_sensitivity(
        [{"year": 2025, "fcf_proxy": 100_000_000}], 100_000_000,
        cost_of_equity_pct=5, terminal_growth_pct=3, forecast_growth_pct=0,
    )
    assert len(sensitivity) == 3
    assert sensitivity[0]["g 4.0%"] is None
    assert sensitivity[2]["g 4.0%"] is not None


def test_selic_source_ignores_future_observations():
    value, observed, future_seen = dcf._latest_non_future_selic([
        {"data": "23/12/2026", "valor": "15,00"},
        {"data": "27/01/2027", "valor": "13,75"},
    ], as_of=pd.Timestamp("2026-12-27").date())

    assert value == pytest.approx(15.0)
    assert observed == "23/12/2026"
    assert future_seen is True

