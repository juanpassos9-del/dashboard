"""Free, source-labelled DCF inputs for the B3 terminal."""

from __future__ import annotations

import io
import math
import unicodedata
import zipfile
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd
import requests
import yfinance as yf


CVM_CODE_BY_SYMBOL = {
    "PETR4": 9512,
    "PRIO3": 22187,
    "RECV3": 25780,
    "VALE3": 4170,
    "GGBR4": 3980,
    "CSNA3": 4030,
    "ITUB4": 19348,
    "BBDC3": 906,
    "BBDC4": 906,
    "BBAS3": 1023,
    "SANB11": 20532,
    "BPAC11": 22616,
    "B3SA3": 21610,
    "ELET3": 2437,
    "EQTL3": 20010,
    "CPFE3": 18660,
    "CMIG4": 2453,
    "WEGE3": 5410,
    "EMBR3": 20087,
    "RENT3": 19739,
    "LREN3": 8133,
    "RADL3": 5258,
    "ABEV3": 23264,
    "SUZB3": 13986,
    "KLBN11": 12653,
    "HAPV3": 24392,
    "FLRY3": 21881,
    "CYRE3": 14460,
    "MULT3": 20982,
}

_CVM_ROOT = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS"
_CVM_CASHFLOW_COLUMNS = [
    "CD_CVM", "DT_REFER", "VERSAO", "ORDEM_EXERC", "DT_FIM_EXERC",
    "CD_CONTA", "DS_CONTA", "VL_CONTA", "ESCALA_MOEDA",
]
_CVM_BALANCE_COLUMNS = [
    "CNPJ_CIA", "CD_CVM", "DT_REFER", "VERSAO", "DT_FIM_EXERC", "CD_CONTA",
    "DS_CONTA", "VL_CONTA", "ESCALA_MOEDA",
]
_CVM_CAPITAL_COLUMNS = [
    "CNPJ_CIA", "DT_REFER", "VERSAO", "QT_ACAO_ORDIN_CAP_INTEGR",
    "QT_ACAO_PREF_CAP_INTEGR", "QT_ACAO_TOTAL_CAP_INTEGR",
    "QT_ACAO_ORDIN_TESOURO", "QT_ACAO_PREF_TESOURO", "QT_ACAO_TOTAL_TESOURO",
]
_FINANCIAL_SECTORS = {"Bancos", "Serviços financeiros"}


def _normalized(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(char for char in raw if not unicodedata.combining(char)).strip().upper()


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _latest_non_future_selic(points: list[dict[str, Any]], *, as_of: date | None = None) -> tuple[float | None, str | None, bool]:
    cutoff = as_of or pd.Timestamp.now(tz="America/Sao_Paulo").date()
    valid = []
    future_seen = False
    for point in points:
        try:
            observed = pd.to_datetime(point.get("data"), dayfirst=True, errors="raise").date()
        except (TypeError, ValueError):
            continue
        if observed > cutoff:
            future_seen = True
            continue
        value = _number(str(point.get("valor", "")).replace(",", "."))
        if value is not None:
            valid.append((observed, value, str(point.get("data"))))
    if not valid:
        return None, None, future_seen
    _, value, source_date = max(valid, key=lambda item: item[0])
    return value, source_date, future_seen


def _scale(value: Any) -> float | None:
    normalized = _normalized(value)
    return {
        "UNIDADE": 1.0,
        "MIL": 1_000.0,
        "MILHAR": 1_000.0,
        "MILHARES": 1_000.0,
        "MILHAO": 1_000_000.0,
        "MILHOES": 1_000_000.0,
    }.get(normalized)


def _read_cvm_csv(archive: zipfile.ZipFile, year: int, statement: str, columns: list[str]) -> pd.DataFrame:
    suffix = f"dfp_cia_aberta_{statement}_{year}.csv"
    name = next((item for item in archive.namelist() if item.endswith(suffix)), None)
    if name is None:
        return pd.DataFrame(columns=columns)
    with archive.open(name) as handle:
        return pd.read_csv(
            io.TextIOWrapper(handle, encoding="latin1"),
            sep=";",
            usecols=lambda column: column in columns,
            dtype={"CNPJ_CIA": "string"} if "CNPJ_CIA" in columns else None,
            low_memory=False,
        )


def _download_archive(year: int) -> zipfile.ZipFile:
    response = requests.get(f"{_CVM_ROOT}/dfp_cia_aberta_{year}.zip", timeout=60)
    response.raise_for_status()
    return zipfile.ZipFile(io.BytesIO(response.content))


def _period_rows(frame: pd.DataFrame, cvm_code: int, fiscal_year: int, order: str) -> pd.DataFrame:
    if frame.empty:
        return frame
    result = frame[
        (pd.to_numeric(frame["CD_CVM"], errors="coerce") == cvm_code)
        & frame["DT_FIM_EXERC"].astype(str).str.startswith(str(fiscal_year))
        & frame["ORDEM_EXERC"].map(_normalized).eq(order)
    ].copy()
    if result.empty:
        return result
    result["_version"] = pd.to_numeric(result["VERSAO"], errors="coerce").fillna(0)
    latest_version = result["_version"].max()
    return result[result["_version"] == latest_version]


def _line_value(rows: pd.DataFrame, account_code: str) -> tuple[float | None, float | None]:
    if rows.empty:
        return None, None
    matches = rows[rows["CD_CONTA"].astype(str).str.strip() == account_code]
    if matches.empty:
        return None, None
    row = matches.sort_values("_version", ascending=False).iloc[0]
    amount, multiplier = _number(row.get("VL_CONTA")), _scale(row.get("ESCALA_MOEDA"))
    if amount is None or multiplier is None:
        return None, None
    return amount * multiplier, multiplier


def _latest_balance(frame: pd.DataFrame, cvm_code: int, fiscal_year: int) -> pd.DataFrame:
    if frame.empty:
        return frame
    rows = frame[
        (pd.to_numeric(frame["CD_CVM"], errors="coerce") == cvm_code)
        & frame["DT_FIM_EXERC"].astype(str).str.startswith(str(fiscal_year))
    ].copy()
    if rows.empty:
        return rows
    rows["_version"] = pd.to_numeric(rows["VERSAO"], errors="coerce").fillna(0)
    return rows[rows["_version"] == rows["_version"].max()]


def _latest_capital(frame: pd.DataFrame, cnpj: str | None) -> dict[str, Any]:
    if not cnpj or "CNPJ_CIA" not in frame:
        return {"shares_outstanding": None, "shares_as_of": None}
    normalized_cnpj = "".join(char for char in str(cnpj) if char.isdigit())
    rows = frame[
        frame["CNPJ_CIA"].astype(str).map(lambda value: "".join(char for char in value if char.isdigit())) == normalized_cnpj
    ].copy()
    if rows.empty:
        return {"shares_outstanding": None, "shares_as_of": None}
    rows["_version"] = pd.to_numeric(rows["VERSAO"], errors="coerce").fillna(0)
    rows = rows.sort_values(["DT_REFER", "_version"])
    row = rows.iloc[-1]
    total = _number(row.get("QT_ACAO_TOTAL_CAP_INTEGR"))
    if total is None:
        total = sum(_number(row.get(key)) or 0.0 for key in (
            "QT_ACAO_ORDIN_CAP_INTEGR", "QT_ACAO_PREF_CAP_INTEGR",
        ))
    treasury = _number(row.get("QT_ACAO_TOTAL_TESOURO"))
    if treasury is None:
        treasury = sum(_number(row.get(key)) or 0.0 for key in (
            "QT_ACAO_ORDIN_TESOURO", "QT_ACAO_PREF_TESOURO",
        ))
    outstanding = total - treasury
    return {
        "shares_outstanding": outstanding if outstanding > 0 else None,
        "shares_as_of": str(row.get("DT_REFER") or "") or None,
    }


def download_dcf_input_screen(
    assets: list[dict[str, str]], *, latest_full_year: int | None = None,
) -> dict[str, Any]:
    """Read three annual CFO/capex observations and current shares/debt from CVM DFP ZIPs."""
    latest_year = latest_full_year or (date.today().year - 1)
    prior_archive_year = latest_year - 1
    errors: list[str] = []
    try:
        current_archive = _download_archive(latest_year)
        prior_archive = _download_archive(prior_archive_year)
        current_cash = _read_cvm_csv(current_archive, latest_year, "DFC_MI_con", _CVM_CASHFLOW_COLUMNS)
        prior_cash = _read_cvm_csv(prior_archive, prior_archive_year, "DFC_MI_con", _CVM_CASHFLOW_COLUMNS)
        prior_cash_direct = _read_cvm_csv(prior_archive, prior_archive_year, "DFC_MD_con", _CVM_CASHFLOW_COLUMNS)
        current_cash_direct = _read_cvm_csv(current_archive, latest_year, "DFC_MD_con", _CVM_CASHFLOW_COLUMNS)
        current_assets = _read_cvm_csv(current_archive, latest_year, "BPA_con", _CVM_BALANCE_COLUMNS)
        current_liabilities = _read_cvm_csv(current_archive, latest_year, "BPP_con", _CVM_BALANCE_COLUMNS)
        prior_assets = _read_cvm_csv(prior_archive, prior_archive_year, "BPA_con", _CVM_BALANCE_COLUMNS)
        prior_liabilities = _read_cvm_csv(prior_archive, prior_archive_year, "BPP_con", _CVM_BALANCE_COLUMNS)
        current_capital = _read_cvm_csv(current_archive, latest_year, "composicao_capital", _CVM_CAPITAL_COLUMNS)
    except (requests.RequestException, zipfile.BadZipFile, StopIteration, ValueError) as exc:
        return {
            "rows": [], "coverage": {"with_two_or_more_fcf_years": 0, "universe": len(assets)},
            "errors": [f"CVM indisponível ({type(exc).__name__})."], "years": [],
            "updated_at": pd.Timestamp.now(tz="UTC").isoformat(),
            "source": "CVM · DFP consolidada",
        }

    # DFP annual packages carry current and comparative periods; prefer each year's final filing.
    annual_sources = [
        (latest_year, current_cash, current_cash_direct, "ULTIMO"),
        (latest_year - 1, prior_cash, prior_cash_direct, "ULTIMO"),
        (latest_year - 2, prior_cash, prior_cash_direct, "PENULTIMO"),
    ]
    rows = []
    for asset in assets:
        symbol = str(asset.get("symbol") or "").upper()
        cvm_code = CVM_CODE_BY_SYMBOL.get(symbol)
        history = []
        if cvm_code is not None:
            for fiscal_year, indirect, direct, order in annual_sources:
                selected = _period_rows(indirect, cvm_code, fiscal_year, order)
                method = "DFC indireta"
                cfo, _ = _line_value(selected, "6.01")
                capex, _ = _line_value(selected, "6.02.01")
                if cfo is None or capex is None:
                    selected = _period_rows(direct, cvm_code, fiscal_year, order)
                    direct_cfo, _ = _line_value(selected, "6.01")
                    direct_capex, _ = _line_value(selected, "6.02.01")
                    if direct_cfo is not None and direct_capex is not None:
                        cfo, capex, method = direct_cfo, direct_capex, "DFC direta"
                fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
                history.append({
                    "year": fiscal_year,
                    "operating_cash_flow": cfo,
                    "capex_cash_flow": capex,
                    "fcf_proxy": fcf,
                    "method": method if fcf is not None else None,
                })

        balance_history = []
        if cvm_code is not None:
            for fiscal_year in (latest_year - 2, latest_year - 1, latest_year):
                balance = {"year": fiscal_year}
                source_frames = (
                    (current_assets, current_liabilities),
                    (prior_assets, prior_liabilities),
                )
                for asset_frame, liability_frame in source_frames:
                    asset_rows = _latest_balance(asset_frame, cvm_code, fiscal_year)
                    liability_rows = _latest_balance(liability_frame, cvm_code, fiscal_year)
                    for key, frame, account in (
                        ("assets", asset_rows, "1"),
                        ("cash", asset_rows, "1.01.01"),
                        ("equity", liability_rows, "2.03"),
                        ("current_debt", liability_rows, "2.01.04"),
                        ("long_debt", liability_rows, "2.02.01"),
                    ):
                        if balance.get(key) is None:
                            value, _ = _line_value(frame.assign(_version=0), account)
                            if value is not None:
                                balance[key] = value
                current_debt_value = balance.get("current_debt")
                long_debt_value = balance.get("long_debt")
                if current_debt_value is not None or long_debt_value is not None:
                    balance["debt"] = (current_debt_value or 0.0) + (long_debt_value or 0.0)
                if balance.get("debt") is not None and balance.get("cash") is not None:
                    balance["net_debt"] = balance["debt"] - balance["cash"]
                balance_history.append(balance)

        balance_by_year = {item["year"]: item for item in balance_history}
        for history_row in history:
            history_row.update(balance_by_year.get(history_row["year"], {}))

        company_cnpj = None
        if cvm_code is not None:
            company_rows = current_assets[pd.to_numeric(current_assets["CD_CVM"], errors="coerce") == cvm_code]
            if not company_rows.empty:
                company_cnpj = str(company_rows.iloc[0].get("CNPJ_CIA") or "")
        capital = _latest_capital(current_capital, company_cnpj) if cvm_code is not None else {
            "shares_outstanding": None, "shares_as_of": None,
        }
        latest_balance = balance_by_year.get(latest_year, {})
        cash = latest_balance.get("cash")
        current_debt = latest_balance.get("debt")
        net_debt = latest_balance.get("net_debt")
        valid_fcf = [item for item in history if item["fcf_proxy"] is not None]
        eligible_sector = asset.get("sector") not in _FINANCIAL_SECTORS
        if cvm_code is None:
            status = "Mapeamento CVM pendente"
        elif not eligible_sector:
            status = "Setor financeiro · DCF não recomendado"
        elif len(valid_fcf) < 2:
            status = "Histórico de fluxo insuficiente"
        elif valid_fcf[-1]["fcf_proxy"] <= 0:
            status = "FCF mais recente não positivo"
        else:
            status = "Inputs disponíveis · proxy FCFE"
        rows.append({
            "symbol": symbol,
            "ticker": asset.get("ticker"),
            "name": asset.get("name") or symbol,
            "sector": asset.get("sector") or "Sem setor",
            "cvm_code": cvm_code,
            "history": history,
            "balance_history": balance_history,
            **capital,
            "cash": cash,
            "debt": current_debt,
            "net_debt": net_debt,
            "status": status,
            "eligible": status == "Inputs disponíveis · proxy FCFE",
            "source": "CVM · DFP consolidada",
        })
        if cvm_code is not None and len(valid_fcf) < 2:
            errors.append(f"{symbol}: DFP sem fluxo e CAPEX comparáveis suficientes.")

    return {
        "rows": rows,
        "coverage": {
            "with_two_or_more_fcf_years": sum(len([x for x in row["history"] if x["fcf_proxy"] is not None]) >= 2 for row in rows),
            "eligible": sum(row["eligible"] for row in rows),
            "universe": len(rows),
        },
        "errors": errors,
        "years": [latest_year - 2, latest_year - 1, latest_year],
        "latest_full_year": latest_year,
        "updated_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "source": "CVM · DFP consolidada · arquivos anuais ZIP",
    }


def fetch_dcf_market_inputs(ticker: str) -> dict[str, Any]:
    """Fetch a Selic proxy and estimate two-year beta versus BOVA11 using free sources."""
    result: dict[str, Any] = {"risk_free_pct": None, "risk_free_date": None, "beta": None, "beta_observations": 0}
    try:
        today = pd.Timestamp.now(tz="America/Sao_Paulo").date()
        first_day = today - timedelta(days=45)
        response = requests.get(
            "https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados",
            params={
                "formato": "json",
                "dataInicial": first_day.strftime("%d/%m/%Y"),
                "dataFinal": today.strftime("%d/%m/%Y"),
            },
            timeout=12,
        )
        response.raise_for_status()
        points = response.json()
        if points:
            rate, rate_date, future_seen = _latest_non_future_selic(points)
            result["risk_free_pct"] = rate
            result["risk_free_date"] = rate_date
            result["risk_free_source"] = (
                "BCB SGS 432 · Meta Selic (proxy curto)" + (" · datas futuras descartadas" if future_seen else "")
            )
            if rate is None:
                result["risk_free_source"] = "BCB SGS sem observação válida até hoje"
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        result["risk_free_source"] = "BCB SGS indisponível"

    try:
        info = yf.Ticker(ticker).info or {}
        shares = _number(info.get("sharesOutstanding"))
        if shares is not None and shares > 0:
            result["shares_outstanding"] = shares
            result["shares_source"] = "Yahoo Finance · sharesOutstanding"
    except Exception:
        result["shares_source"] = "Ações em circulação indisponíveis"

    try:
        prices = yf.download(
            [ticker, "BOVA11.SA"], period="2y", interval="1d", auto_adjust=True,
            progress=False, threads=False, timeout=18,
        )
        close = prices.get("Close") if isinstance(prices, pd.DataFrame) else None
        if isinstance(close, pd.Series):
            close = close.to_frame(name=ticker)
        if isinstance(close, pd.DataFrame) and not close.empty:
            if isinstance(prices.columns, pd.MultiIndex):
                first = prices.columns.get_level_values(0)
                if "Close" not in first and "Close" in prices.columns.get_level_values(-1):
                    close = prices.xs("Close", axis=1, level=-1)
            asset_key = ticker if ticker in close.columns else next((c for c in close.columns if str(c).upper() == ticker.upper()), None)
            benchmark_key = next((c for c in close.columns if str(c).upper() == "BOVA11.SA"), None)
            if asset_key is not None and benchmark_key is not None:
                returns = close[[asset_key, benchmark_key]].pct_change(fill_method=None).dropna()
                variance = float(returns[benchmark_key].var()) if len(returns) >= 60 else 0.0
                if variance > 0:
                    result["beta"] = float(returns[asset_key].cov(returns[benchmark_key]) / variance)
                    result["beta_observations"] = int(len(returns))
                    result["beta_source"] = "Yahoo Finance · retornos diários 2 anos vs BOVA11"
    except Exception:
        result["beta_source"] = "Beta histórico indisponível"
    return result


def calculate_dcf_scenario(
    history: list[dict[str, Any]],
    shares_outstanding: float | None,
    *,
    cost_of_equity_pct: float,
    forecast_growth_pct: float,
    terminal_growth_pct: float,
    forecast_years: int = 5,
) -> dict[str, Any]:
    valid = sorted(
        (item for item in history if _number(item.get("fcf_proxy")) is not None),
        key=lambda item: int(item["year"]),
    )
    result: dict[str, Any] = {
        "equity_value": None, "value_per_share": None, "status": "Dados insuficientes",
        "projections": [], "base_fcf": None,
    }
    if not valid:
        return result
    base_fcf = _number(valid[-1].get("fcf_proxy"))
    ke = cost_of_equity_pct / 100.0
    growth = forecast_growth_pct / 100.0
    terminal_growth = terminal_growth_pct / 100.0
    if base_fcf is None or base_fcf <= 0:
        result["status"] = "FCF base não positivo"
        return result
    if not (0 < ke <= 1) or not (-0.5 <= growth <= 1) or not (-0.1 <= terminal_growth < ke):
        result["status"] = "Premissas inválidas · Ke precisa superar g terminal"
        return result
    projections = []
    present_value = 0.0
    for year in range(1, max(1, int(forecast_years)) + 1):
        fcf = base_fcf * ((1 + growth) ** year)
        pv = fcf / ((1 + ke) ** year)
        projections.append({"year": year, "fcf": fcf, "present_value": pv})
        present_value += pv
    terminal_value = projections[-1]["fcf"] * (1 + terminal_growth) / (ke - terminal_growth)
    terminal_pv = terminal_value / ((1 + ke) ** int(forecast_years))
    equity_value = present_value + terminal_pv
    value_per_share = equity_value / shares_outstanding if shares_outstanding is not None and shares_outstanding > 0 else None
    result.update({
        "equity_value": equity_value,
        "value_per_share": value_per_share,
        "status": "Cenário calculado · FCFE proxy" if value_per_share is not None else "Equity calculado · faltam ações em circulação",
        "base_fcf": base_fcf,
        "projections": projections,
        "terminal_value": terminal_value,
        "terminal_present_value": terminal_pv,
        "forecast_pv": present_value,
        "terminal_share_pct": terminal_pv / equity_value * 100 if equity_value else None,
        "years_observed": [int(item["year"]) for item in valid],
    })
    return result


def build_dcf_sensitivity(
    history: list[dict[str, Any]], shares_outstanding: float | None,
    *, cost_of_equity_pct: float, terminal_growth_pct: float, forecast_growth_pct: float,
) -> list[dict[str, Any]]:
    rows = []
    for ke_delta in (-2.0, 0.0, 2.0):
        row: dict[str, Any] = {"Ke · %": cost_of_equity_pct + ke_delta}
        for growth_delta in (-1.0, 0.0, 1.0):
            g = terminal_growth_pct + growth_delta
            key = f"g {g:.1f}%"
            scenario = calculate_dcf_scenario(
                history, shares_outstanding,
                cost_of_equity_pct=cost_of_equity_pct + ke_delta,
                forecast_growth_pct=forecast_growth_pct,
                terminal_growth_pct=g,
            )
            row[key] = scenario.get("value_per_share")
        rows.append(row)
    return rows

