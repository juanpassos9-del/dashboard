"""IFIX constituent collection and deterministic FII market analytics."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import zipfile
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests

IFIX_TICKER = "IFIX.SA"
IFIX_PORTFOLIO_URL = "https://sistemaswebb3-listados.b3.com.br/indexProxy/indexCall/GetPortfolioDay/{}"
IFIX_HISTORY_URL = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{}"
CVM_FII_ARCHIVE_URL = "https://dados.cvm.gov.br/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{}.zip"
FII_CROSSWALK_URL = "https://developers.lummios.com.br/dados/universo-ativos.csv"
FII_MAX_REPORT_AGE_DAYS = 75

# Used only when the public B3 portfolio endpoint is unavailable. The live
# portfolio remains the preferred universe and is refreshed with the quote data.
FII_FALLBACK_SYMBOLS = (
    "AFHI11", "ALZR11", "BCFF11", "BCRI11", "BRCO11", "BRCR11", "BTLG11",
    "CPTS11", "DEVA11", "GARE11", "GGRC11", "HCTR11", "HGBS11", "HGCR11",
    "HGRE11", "HGLG11", "HSML11", "IRDM11", "KNSC11", "KNCR11", "KNHY11",
    "KNIP11", "KNRI11", "MALL11", "MXRF11", "PATL11", "PVBI11", "RBRF11",
    "RBRR11", "RECR11", "RZTR11", "SNCI11", "TGAR11", "TRXF11", "VGHF11",
    "VGIR11", "VILG11", "VISC11", "XPLG11", "XPML11",
)


def _weight(value: Any) -> float | None:
    if value is None:
        return None
    try:
        raw = str(value).strip()
        parsed = float(raw.replace(".", "").replace(",", ".") if "," in raw else raw)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _fallback_universe() -> list[dict[str, Any]]:
    return [
        {
            "symbol": symbol,
            "ticker": f"{symbol}.SA",
            "name": symbol,
            "class": "FII",
            "sector": "FII · IFIX (cesta de contingência)",
            "weight_pct": None,
        }
        for symbol in FII_FALLBACK_SYMBOLS
    ]


def fetch_ifix_constituents() -> dict[str, Any]:
    """Read the current theoretical IFIX portfolio from B3, with a bounded fallback."""
    params = {
        "language": "pt-br",
        "pageNumber": 1,
        "pageSize": 200,
        "index": "IFIX",
        "segment": "1",
    }
    token = base64.b64encode(json.dumps(params, separators=(",", ":")).encode("utf-8")).decode("ascii")
    try:
        response = requests.get(
            IFIX_PORTFOLIO_URL.format(token),
            headers={"User-Agent": "TerminalTTS/1.0 (market-data research)"},
            timeout=12,
        )
        response.raise_for_status()
        payload = response.json()
        raw_rows = payload.get("results") if isinstance(payload, dict) else None
        rows = []
        for item in raw_rows or []:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("cod") or "").strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{4,8}", symbol):
                continue
            rows.append({
                "symbol": symbol,
                "ticker": f"{symbol}.SA",
                "name": str(item.get("asset") or symbol).strip(),
                "class": "FII",
                "sector": "FII · IFIX",
                "weight_pct": _weight(item.get("part")),
            })
        if not rows:
            raise ValueError("A carteira retornou sem componentes válidos.")
        header = payload.get("header") or {}
        return {
            "rows": rows,
            "source": "B3 · carteira teórica IFIX",
            "date": header.get("date"),
            "note": None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {
            "rows": _fallback_universe(),
            "source": "Cesta de contingência · composição B3 indisponível",
            "date": None,
            "note": f"A carteira atual do IFIX não foi recebida ({type(exc).__name__}); foi usada uma cesta local de FIIs para manter a análise disponível.",
        }


def _brazilian_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        raw = str(value).strip()
        parsed = float(raw.replace(".", "").replace(",", ".") if "," in raw else raw)
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    except (TypeError, ValueError):
        return None


def fetch_ifix_history(years: list[int] | None = None) -> pd.DataFrame:
    """Fetch official daily IFIX levels from B3's public year-by-month matrix."""
    current_year = datetime.now(ZoneInfo("America/Sao_Paulo")).year
    requested_years = sorted(set(years or [current_year - 1, current_year]))
    observations: dict[pd.Timestamp, float] = {}
    for year in requested_years:
        params = {"language": "pt-br", "index": "IFIX", "year": str(year)}
        token = base64.b64encode(json.dumps(params, separators=(",", ":")).encode("utf-8")).decode("ascii")
        try:
            response = requests.get(
                IFIX_HISTORY_URL.format(token),
                headers={"User-Agent": "TerminalTTS/1.0 (market-data research)"},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            results = payload.get("results") if isinstance(payload, dict) else None
            for item in results or []:
                if not isinstance(item, dict):
                    continue
                day = int(item.get("day"))
                for month in range(1, 13):
                    value = _brazilian_number(item.get(f"rateValue{month}"))
                    if value is None:
                        continue
                    try:
                        observations[pd.Timestamp(year=year, month=month, day=day)] = value
                    except ValueError:
                        continue
        except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError):
            continue
    if not observations:
        return pd.DataFrame(columns=["Close"])
    return pd.DataFrame({"Close": pd.Series(observations).sort_index()})


def _close(frame: pd.DataFrame | None) -> pd.Series:
    if frame is None or frame.empty or "Close" not in frame:
        return pd.Series(dtype=float)
    values = pd.to_numeric(frame["Close"], errors="coerce")
    return values[values > 0].dropna()


def _return(close: pd.Series, sessions: int) -> float | None:
    if len(close) <= sessions:
        return None
    base, latest = float(close.iloc[-sessions - 1]), float(close.iloc[-1])
    return (latest / base - 1) * 100 if base > 0 else None


def _breadth(values: list[float]) -> float | None:
    return sum(value > 0 for value in values) / len(values) * 100 if values else None


def _median(values: list[float]) -> float | None:
    return float(pd.Series(values, dtype=float).median()) if values else None


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _column(frame: pd.DataFrame, *names: str) -> str | None:
    lookup = {str(name).strip().lower(): name for name in frame.columns}
    return next((lookup[name.lower()] for name in names if name.lower() in lookup), None)


def _cnpj_digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def build_fii_fundamental_rows(
    crosswalk_rows: list[dict[str, Any]],
    complement_rows: list[dict[str, Any]],
    general_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build monthly NAV and trailing distributions from structured CVM reports."""
    crosswalk = pd.DataFrame(crosswalk_rows or [])
    complement = pd.DataFrame(complement_rows or [])
    general = pd.DataFrame(general_rows or [])
    if crosswalk.empty or complement.empty:
        return []

    ticker_col = _column(crosswalk, "ticker")
    cnpj_col = _column(crosswalk, "cnpj")
    if not ticker_col or not cnpj_col:
        return []
    cvm_cnpj_col = _column(complement, "CNPJ_Fundo_Classe", "CNPJ_CIA", "CNPJ_Fundo")
    ref_col = _column(complement, "Data_Referencia", "DT_REFER")
    version_col = _column(complement, "Versao", "VERSAO")
    nav_col = _column(complement, "Valor_Patrimonial_Cotas", "VL_PATRIM_COTA")
    dy_col = _column(complement, "Percentual_Dividend_Yield_Mes", "PCT_DIVIDEND_YIELD_MES")
    if not all((cvm_cnpj_col, ref_col, nav_col, dy_col)):
        return []

    normalized = complement.copy()
    normalized["_cnpj"] = normalized[cvm_cnpj_col].map(_cnpj_digits)
    normalized["_ref"] = pd.to_datetime(normalized[ref_col], errors="coerce").dt.to_period("M")
    normalized["_version"] = pd.to_numeric(normalized[version_col], errors="coerce").fillna(0) if version_col else 0
    normalized["_nav"] = pd.to_numeric(normalized[nav_col], errors="coerce")
    normalized["_dy"] = pd.to_numeric(normalized[dy_col], errors="coerce")
    normalized = normalized.dropna(subset=["_ref"])
    normalized = normalized.sort_values(["_cnpj", "_ref", "_version"])
    normalized = normalized.drop_duplicates(["_cnpj", "_ref"], keep="last")

    submissions: dict[tuple[str, pd.Period], str] = {}
    if not general.empty:
        general_cnpj = _column(general, "CNPJ_Fundo_Classe", "CNPJ_CIA", "CNPJ_Fundo")
        general_ref = _column(general, "Data_Referencia", "DT_REFER")
        delivery_col = _column(general, "Data_Entrega", "DT_RECEB")
        general_version = _column(general, "Versao", "VERSAO")
        if general_cnpj and general_ref and delivery_col:
            g = general.copy()
            g["_cnpj"] = g[general_cnpj].map(_cnpj_digits)
            g["_ref"] = pd.to_datetime(g[general_ref], errors="coerce").dt.to_period("M")
            g["_delivery"] = pd.to_datetime(g[delivery_col], errors="coerce")
            g["_version"] = pd.to_numeric(g[general_version], errors="coerce").fillna(0) if general_version else 0
            g = g.dropna(subset=["_ref", "_delivery"]).sort_values(["_cnpj", "_ref", "_version", "_delivery"])
            for row in g.drop_duplicates(["_cnpj", "_ref"], keep="last").to_dict("records"):
                submissions[(row["_cnpj"], row["_ref"])] = row["_delivery"].date().isoformat()

    by_cnpj: dict[str, list[dict[str, Any]]] = {}
    for row in normalized.to_dict("records"):
        by_cnpj.setdefault(row["_cnpj"], []).append(row)

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for mapping in crosswalk.to_dict("records"):
        symbol = str(mapping.get(ticker_col) or "").strip().upper()
        cnpj = _cnpj_digits(mapping.get(cnpj_col))
        if not symbol or not cnpj or symbol in seen:
            continue
        seen.add(symbol)
        history = by_cnpj.get(cnpj, [])
        if not history:
            continue
        history_by_month = {row["_ref"]: row for row in history}
        latest_report = max(history_by_month)
        nav_records = [row for row in history if _number(row.get("_nav")) is not None and float(row["_nav"]) > 0]
        latest_nav_record = max(nav_records, key=lambda row: row["_ref"]) if nav_records else None

        months = [latest_report - offset for offset in range(11, -1, -1)]
        cash_distributions: list[float] = []
        valid_months = 0
        for month in months:
            current = history_by_month.get(month)
            previous = history_by_month.get(month - 1)
            current_dy = _number(current.get("_dy")) if current else None
            previous_nav = _number(previous.get("_nav")) if previous else None
            if current_dy is None or previous_nav is None or previous_nav <= 0:
                continue
            # CVM publishes monthly yield as a fraction of the prior month's NAV.
            cash_distributions.append(current_dy * previous_nav)
            valid_months += 1

        latest_report_row = history_by_month[latest_report]
        latest_nav = _number(latest_nav_record.get("_nav")) if latest_nav_record else None
        latest_month_dy = _number(latest_report_row.get("_dy"))
        result.append({
            "symbol": symbol,
            "cnpj": cnpj,
            "segment": str(mapping.get("setor") or "").strip() or None,
            "name": str(mapping.get("nome") or "").strip() or symbol,
            "nav_per_share": latest_nav,
            "nav_reference_month": str(latest_nav_record["_ref"]) if latest_nav_record else None,
            "report_reference_month": str(latest_report),
            "report_submission_date": submissions.get((cnpj, latest_report)),
            "monthly_dy_pct": latest_month_dy * 100 if latest_month_dy is not None else None,
            "distribution_12m_per_share": sum(cash_distributions) if valid_months == 12 else None,
            "distribution_months_covered": valid_months,
            "distribution_12m_complete": valid_months == 12,
            "source": "CVM · Informe Mensal Estruturado",
        })
    return result


def fetch_fii_fundamentals(years: list[int] | None = None) -> dict[str, Any]:
    """Fetch public CVM FII monthly reports and a licensed ticker/CNPJ crosswalk."""
    current_year = datetime.now(ZoneInfo("America/Sao_Paulo")).year
    requested_years = sorted(set(years or [current_year - 1, current_year]))
    headers = {"User-Agent": "TerminalTTS/1.0 (market-data research)"}
    errors: list[str] = []
    try:
        crosswalk_response = requests.get(FII_CROSSWALK_URL, headers=headers, timeout=20)
        crosswalk_response.raise_for_status()
        crosswalk = pd.read_csv(io.BytesIO(crosswalk_response.content), dtype=str)
        class_col = _column(crosswalk, "classe")
        if class_col:
            crosswalk = crosswalk[crosswalk[class_col].str.lower().eq("fii")]
        crosswalk_rows = crosswalk.to_dict("records")
    except (requests.RequestException, pd.errors.ParserError, UnicodeDecodeError, ValueError) as exc:
        return {
            "rows": [], "status": "error", "source": "CVM · Informe Mensal Estruturado",
            "errors": [f"ticker/CNPJ: {type(exc).__name__}"],
        }

    complement_rows: list[dict[str, Any]] = []
    general_rows: list[dict[str, Any]] = []
    loaded_years: list[int] = []
    for year in requested_years:
        try:
            response = requests.get(CVM_FII_ARCHIVE_URL.format(year), headers=headers, timeout=30)
            response.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                for prefix, destination in (("complemento", complement_rows), ("geral", general_rows)):
                    name = f"inf_mensal_fii_{prefix}_{year}.csv"
                    if name not in archive.namelist():
                        continue
                    raw = archive.read(name)
                    parsed = None
                    for encoding in ("utf-8-sig", "latin-1"):
                        try:
                            parsed = pd.read_csv(io.BytesIO(raw), sep=";", dtype=str, encoding=encoding)
                            break
                        except UnicodeDecodeError:
                            continue
                    if parsed is not None:
                        destination.extend(parsed.to_dict("records"))
            if any(str(row.get("Data_Referencia") or row.get("DT_REFER") or "").startswith(str(year)) for row in complement_rows):
                loaded_years.append(year)
        except (requests.RequestException, zipfile.BadZipFile, KeyError, pd.errors.ParserError, ValueError) as exc:
            errors.append(f"CVM {year}: {type(exc).__name__}")

    rows = build_fii_fundamental_rows(crosswalk_rows, complement_rows, general_rows)
    status = "ok" if rows and len(loaded_years) == len(requested_years) and not errors else "partial" if rows else "error"
    return {
        "rows": rows,
        "status": status,
        "source": "CVM · Informe Mensal Estruturado",
        "crosswalk_source": "Lummios · universo ticker/CNPJ (CC BY 4.0)",
        "loaded_years": loaded_years,
        "errors": errors,
        "fetched_at": datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(),
    }


def build_fii_valuation_screen(
    fii_report: dict[str, Any] | None,
    fundamentals: dict[str, Any] | None,
    *,
    pvp_limit: float = 1.0,
    dy_min_pct: float = 14.0,
    min_turnover_brl: float = 0.0,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Join market prices with CVM NAV/distributions and apply transparent filters."""
    fii_report = fii_report or {}
    fundamentals = fundamentals or {}
    as_of = as_of or datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    universe = fii_report.get("universe_rows") or fii_report.get("rows") or []
    market_by_symbol = {str(row.get("symbol") or "").upper(): row for row in fii_report.get("rows") or []}
    fundamental_by_symbol = {str(row.get("symbol") or "").upper(): row for row in fundamentals.get("rows") or []}
    rows: list[dict[str, Any]] = []
    for asset in universe:
        symbol = str(asset.get("symbol") or "").upper()
        market = market_by_symbol.get(symbol, {})
        fundamental = fundamental_by_symbol.get(symbol, {})
        price = _number(market.get("price"))
        nav = _number(fundamental.get("nav_per_share"))
        pvp = price / nav if price is not None and nav is not None and nav > 0 else None
        distribution = _number(fundamental.get("distribution_12m_per_share"))
        dy_12m = distribution / price * 100 if distribution is not None and price is not None and price > 0 else None
        turnover = _number(market.get("turnover_proxy_20d_brl"))
        submission = pd.to_datetime(fundamental.get("report_submission_date"), errors="coerce")
        age_days = (as_of - submission.date()).days if not pd.isna(submission) else None
        ttm_complete = bool(fundamental.get("distribution_12m_complete"))
        pvp_pass = pvp is not None and pvp < pvp_limit
        dy_pass = dy_12m is not None and dy_12m >= dy_min_pct
        liquidity_pass = min_turnover_brl <= 0 or (turnover is not None and turnover >= min_turnover_brl)
        if nav is None:
            data_quality = "VPA indisponível"
        elif not ttm_complete:
            data_quality = f"Série de rendimentos incompleta ({int(fundamental.get('distribution_months_covered') or 0)}/12)"
        elif age_days is None:
            data_quality = "Data de entrega CVM indisponível"
        elif age_days > FII_MAX_REPORT_AGE_DAYS:
            data_quality = f"Informe CVM antigo ({age_days} dias)"
        elif price is None:
            data_quality = "Cotação indisponível"
        else:
            data_quality = "Dados suficientes"

        eligible = data_quality == "Dados suficientes" and pvp_pass and dy_pass and liquidity_pass
        if eligible:
            screening = "Atende aos filtros"
        elif data_quality != "Dados suficientes":
            screening = "Revisar dados"
        else:
            failed = []
            if not pvp_pass:
                failed.append(f"P/VP ≥ {pvp_limit:.2f}" if pvp is not None else "P/VP indisponível")
            if not dy_pass:
                failed.append(f"DY < {dy_min_pct:.1f}%" if dy_12m is not None else "DY 12m indisponível")
            if not liquidity_pass:
                failed.append("liquidez abaixo do filtro")
            screening = "Não atende: " + ", ".join(failed)

        rows.append({
            **asset,
            "price": price,
            "price_date": market.get("date"),
            "nav_per_share": nav,
            "nav_reference_month": fundamental.get("nav_reference_month"),
            "report_reference_month": fundamental.get("report_reference_month"),
            "report_submission_date": fundamental.get("report_submission_date"),
            "report_age_days": age_days,
            "pvp": pvp,
            "dy_12m_market_pct": dy_12m,
            "distribution_months_covered": int(fundamental.get("distribution_months_covered") or 0),
            "turnover_proxy_20d_brl": turnover,
            "data_quality": data_quality,
            "pvp_pass": pvp_pass,
            "dy_pass": dy_pass,
            "eligible": eligible,
            "screening": screening,
        })
    return {
        "rows": rows,
        "coverage": {
            "universe": len(universe),
            "nav": sum(row.get("nav_per_share") is not None for row in rows),
            "complete_dy_12m": sum(row.get("distribution_months_covered") == 12 for row in rows),
            "eligible": sum(bool(row.get("eligible")) for row in rows),
        },
        "source": fundamentals.get("source") or "CVM indisponível",
        "crosswalk_source": fundamentals.get("crosswalk_source"),
        "status": fundamentals.get("status") or "unavailable",
        "errors": fundamentals.get("errors") or [],
        "pvp_limit": pvp_limit,
        "dy_min_pct": dy_min_pct,
        "min_turnover_brl": min_turnover_brl,
    }


def build_fii_intelligence(data: dict[str, Any] | None) -> dict[str, Any]:
    """Describe breadth and relative strength in the covered IFIX constituents."""
    data = data or {}
    rows = [row for row in (data.get("rows") or []) if isinstance(row, dict)]
    weekly = [row for row in rows if _number(row.get("return_5d")) is not None]
    relative = [row for row in rows if _number(row.get("relative_5d")) is not None]
    breadth = _number((data.get("breadth") or {}).get("5d"))
    median_weekly = _number((data.get("median_return") or {}).get("5d"))
    ifix_weekly = _number((data.get("benchmark") or {}).get("return_5d"))
    median_relative = _number((data.get("weekly_relative") or {}).get("median_pp"))

    if len(weekly) < 3:
        headline = "Cobertura insuficiente para uma leitura ampla dos FIIs"
        detail = f"Há {len(weekly)} fundos com retorno semanal calculável; a amostra não sustenta uma classificação de amplitude."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly > 0:
        headline = "Avanço semanal disseminado, com IFIX positivo"
        detail = f"{breadth:.0f}% dos FIIs cobertos subiram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly < 0:
        headline = "Pressão semanal disseminada, com IFIX negativo"
        detail = f"{100 - breadth:.0f}% dos FIIs cobertos caíram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly <= 0:
        headline = "Amplitude positiva sem confirmação do IFIX"
        detail = f"A maioria dos fundos cobertos avançou ({breadth:.0f}%), mas o IFIX não acompanhou ({ifix_weekly:+.2f}%), sugerindo desempenho desigual entre componentes."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly >= 0:
        headline = "IFIX resiliente apesar da maioria em queda"
        detail = f"Só {breadth:.0f}% dos fundos cobertos subiram, enquanto o IFIX marcou {ifix_weekly:+.2f}%; o índice e a amplitude estão divergentes."
    else:
        breadth_text = f"{breadth:.0f}%" if breadth is not None else "indisponível"
        median_text = f"{median_weekly:+.2f}%" if median_weekly is not None else "indisponível"
        headline = "Rotação e dispersão entre os FIIs"
        detail = f"A amplitude semanal foi de {breadth_text} e o retorno mediano de {median_text}; a direção não foi uniforme na cesta coberta."

    best_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0, reverse=True)[:3]
    weakest_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0)[:3]
    return {
        "headline": headline,
        "detail": detail,
        "coverage": len(rows),
        "weekly_coverage": len(weekly),
        "median_relative_pp": median_relative,
        "relative_leaders": best_relative,
        "relative_laggards": weakest_relative,
        "basis": "Retornos de fechamento ajustado e comparação com IFIX; descrição estatística da amostra, não recomendação.",
    }


def build_fii_report(
    frames: dict[str, pd.DataFrame],
    constituents: list[dict[str, Any]] | None,
    *,
    ifix_ticker: str = IFIX_TICKER,
    constituent_source: str | None = None,
    constituent_date: str | None = None,
    constituent_note: str | None = None,
    benchmark_source: str | None = None,
) -> dict[str, Any]:
    """Build daily, weekly, monthly, quarterly and risk metrics for IFIX FIIs."""
    index_close = _close(frames.get(ifix_ticker))
    index_returns = {
        "1d": _return(index_close, 1),
        "5d": _return(index_close, 5),
        "21d": _return(index_close, 21),
        "63d": _return(index_close, 63),
    }
    benchmark_date = pd.Timestamp(index_close.index[-1]).normalize() if not index_close.empty else None
    rows: list[dict[str, Any]] = []
    for asset in constituents or []:
        ticker = str(asset.get("ticker") or "").strip()
        if not ticker:
            continue
        frame = frames.get(ticker)
        close = _close(frame)
        if close.empty:
            continue
        if benchmark_date is not None:
            close = close[pd.DatetimeIndex(pd.to_datetime(close.index)).normalize() <= benchmark_date]
        if close.empty:
            continue
        last_date = pd.Timestamp(close.index[-1]).normalize()
        benchmark_aligned = benchmark_date is not None and last_date == benchmark_date
        returns = close.pct_change().dropna()
        daily_returns = {
            "return_1d": _return(close, 1),
            "return_5d": _return(close, 5),
            "return_21d": _return(close, 21),
            "return_63d": _return(close, 63),
        }
        if benchmark_date is not None and not benchmark_aligned:
            daily_returns = {key: None for key in daily_returns}
        volume = pd.to_numeric(frame.get("Volume", pd.Series(dtype=float)), errors="coerce")
        volume = volume.reindex(close.index).dropna()
        turnover = (close.reindex(volume.index) * volume).dropna()
        ma20 = float(close.tail(20).mean()) if len(close) >= 20 else None
        ma50 = float(close.tail(50).mean()) if len(close) >= 50 else None
        price = float(close.iloc[-1])
        if ma20 is not None and ma50 is not None and price > ma20 > ma50:
            trend = "Alta alinhada"
        elif ma20 is not None and ma50 is not None and price < ma20 < ma50:
            trend = "Baixa alinhada"
        elif ma20 is None or ma50 is None:
            trend = "Histórico insuficiente"
        else:
            trend = "Misto"
        drawdown = close.tail(64) / close.tail(64).cummax() - 1
        volatility = float(returns.tail(21).std(ddof=1) * math.sqrt(252) * 100) if len(returns) >= 10 else None
        rows.append({
            **asset,
            "price": price,
            "date": last_date.date().isoformat(),
            "benchmark_aligned": benchmark_aligned,
            **daily_returns,
            "relative_1d": daily_returns["return_1d"] - index_returns["1d"] if daily_returns["return_1d"] is not None and index_returns["1d"] is not None else None,
            "relative_5d": daily_returns["return_5d"] - index_returns["5d"] if daily_returns["return_5d"] is not None and index_returns["5d"] is not None else None,
            "relative_21d": daily_returns["return_21d"] - index_returns["21d"] if daily_returns["return_21d"] is not None and index_returns["21d"] is not None else None,
            "relative_63d": daily_returns["return_63d"] - index_returns["63d"] if daily_returns["return_63d"] is not None and index_returns["63d"] is not None else None,
            "volatility_21d_annualized": volatility,
            "max_drawdown_63d": float(drawdown.min() * 100) if not drawdown.empty else None,
            "turnover_proxy_20d_brl": float(turnover.tail(20).median()) if len(turnover) >= 5 else None,
            "trend": trend,
        })

    available = {
        period: [row[key] for row in rows if row.get(key) is not None]
        for period, key in (("1d", "return_1d"), ("5d", "return_5d"), ("21d", "return_21d"), ("63d", "return_63d"))
    }
    weekly_relative = [row["relative_5d"] for row in rows if row.get("relative_5d") is not None]
    outperforming = sum(value > 0 for value in weekly_relative)
    return {
        "rows": rows,
        "universe_rows": list(constituents or []),
        "benchmark": {
            "symbol": "IFIX",
            "ticker": ifix_ticker,
            "price": float(index_close.iloc[-1]) if not index_close.empty else None,
            "date": benchmark_date.date().isoformat() if benchmark_date is not None else None,
            **{f"return_{period}": value for period, value in index_returns.items()},
        },
        "coverage": {
            "available": len(rows),
            "aligned": sum(bool(row.get("benchmark_aligned")) for row in rows),
            "universe": len(constituents or []),
        },
        "breadth": {period: _breadth(values) for period, values in available.items()},
        "median_return": {period: _median(values) for period, values in available.items()},
        "weekly_relative": {
            "outperforming": outperforming,
            "valid": len(weekly_relative),
            "share_pct": outperforming / len(weekly_relative) * 100 if weekly_relative else None,
            "median_pp": _median(weekly_relative),
        },
        "constituent_source": constituent_source or "Fonte não identificada",
        "constituent_date": constituent_date,
        "constituent_note": constituent_note,
        "quote_source": "Yahoo Finance · FIIs em histórico diário ajustado; atraso possível",
        "benchmark_source": benchmark_source or "Yahoo Finance · histórico diário; atraso possível",
    }
