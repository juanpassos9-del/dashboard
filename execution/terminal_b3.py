"""Deterministic sector and asset-class analysis for Brazilian-listed assets."""

from __future__ import annotations

import math
import time
from typing import Any

import pandas as pd
import requests
import yfinance as yf

from execution.fundamental_quality_quant import build_fundamental_quality_screen
from execution.terminal_b3_fii import build_fii_report, fetch_ifix_constituents, fetch_ifix_history

ASSET_UNIVERSE: list[dict[str, str]] = [
    {"symbol": "PETR4", "ticker": "PETR4.SA", "name": "Petrobras PN", "class": "Ação", "sector": "Petróleo e gás"},
    {"symbol": "PRIO3", "ticker": "PRIO3.SA", "name": "PRIO", "class": "Ação", "sector": "Petróleo e gás"},
    {"symbol": "RECV3", "ticker": "RECV3.SA", "name": "PetroReconcavo", "class": "Ação", "sector": "Petróleo e gás"},
    {"symbol": "VALE3", "ticker": "VALE3.SA", "name": "Vale", "class": "Ação", "sector": "Mineração e siderurgia"},
    {"symbol": "GGBR4", "ticker": "GGBR4.SA", "name": "Gerdau PN", "class": "Ação", "sector": "Mineração e siderurgia"},
    {"symbol": "CSNA3", "ticker": "CSNA3.SA", "name": "CSN", "class": "Ação", "sector": "Mineração e siderurgia"},
    {"symbol": "ITUB4", "ticker": "ITUB4.SA", "name": "Itaú Unibanco PN", "class": "Ação", "sector": "Bancos"},
    {"symbol": "BBDC3", "ticker": "BBDC3.SA", "name": "Bradesco ON", "class": "Ação", "sector": "Bancos"},
    {"symbol": "BBDC4", "ticker": "BBDC4.SA", "name": "Bradesco PN", "class": "Ação", "sector": "Bancos"},
    {"symbol": "BBAS3", "ticker": "BBAS3.SA", "name": "Banco do Brasil", "class": "Ação", "sector": "Bancos"},
    {"symbol": "SANB11", "ticker": "SANB11.SA", "name": "Santander Brasil Unit", "class": "Ação", "sector": "Bancos"},
    {"symbol": "BPAC11", "ticker": "BPAC11.SA", "name": "BTG Pactual Unit", "class": "Ação", "sector": "Bancos"},
    {"symbol": "B3SA3", "ticker": "B3SA3.SA", "name": "B3", "class": "Ação", "sector": "Serviços financeiros"},
    {"symbol": "ELET3", "ticker": "ELET3.SA", "name": "Axia Energia ON", "class": "Ação", "sector": "Energia elétrica"},
    {"symbol": "EQTL3", "ticker": "EQTL3.SA", "name": "Equatorial", "class": "Ação", "sector": "Energia elétrica"},
    {"symbol": "CPFE3", "ticker": "CPFE3.SA", "name": "CPFL Energia", "class": "Ação", "sector": "Energia elétrica"},
    {"symbol": "CMIG4", "ticker": "CMIG4.SA", "name": "Cemig PN", "class": "Ação", "sector": "Energia elétrica"},
    {"symbol": "WEGE3", "ticker": "WEGE3.SA", "name": "WEG", "class": "Ação", "sector": "Indústria"},
    {"symbol": "EMBR3", "ticker": "EMBR3.SA", "name": "Embraer", "class": "Ação", "sector": "Indústria"},
    {"symbol": "RENT3", "ticker": "RENT3.SA", "name": "Localiza", "class": "Ação", "sector": "Consumo cíclico"},
    {"symbol": "LREN3", "ticker": "LREN3.SA", "name": "Lojas Renner", "class": "Ação", "sector": "Consumo cíclico"},
    {"symbol": "RADL3", "ticker": "RADL3.SA", "name": "Raia Drogasil", "class": "Ação", "sector": "Consumo defensivo"},
    {"symbol": "ABEV3", "ticker": "ABEV3.SA", "name": "Ambev", "class": "Ação", "sector": "Consumo defensivo"},
    {"symbol": "SUZB3", "ticker": "SUZB3.SA", "name": "Suzano", "class": "Ação", "sector": "Papel e celulose"},
    {"symbol": "KLBN11", "ticker": "KLBN11.SA", "name": "Klabin Unit", "class": "Ação", "sector": "Papel e celulose"},
    {"symbol": "HAPV3", "ticker": "HAPV3.SA", "name": "Hapvida", "class": "Ação", "sector": "Saúde"},
    {"symbol": "FLRY3", "ticker": "FLRY3.SA", "name": "Fleury", "class": "Ação", "sector": "Saúde"},
    {"symbol": "CYRE3", "ticker": "CYRE3.SA", "name": "Cyrela", "class": "Ação", "sector": "Imobiliário"},
    {"symbol": "MULT3", "ticker": "MULT3.SA", "name": "Multiplan", "class": "Ação", "sector": "Imobiliário"},
    {"symbol": "BOVA11", "ticker": "BOVA11.SA", "name": "Ibovespa ETF", "class": "ETF", "sector": "Índice amplo"},
    {"symbol": "SMAL11", "ticker": "SMAL11.SA", "name": "Small Caps ETF", "class": "ETF", "sector": "Small caps"},
    {"symbol": "DIVO11", "ticker": "DIVO11.SA", "name": "Dividendos ETF", "class": "ETF", "sector": "Dividendos"},
    {"symbol": "IVVB11", "ticker": "IVVB11.SA", "name": "S&P 500 ETF", "class": "ETF", "sector": "Exterior"},
    {"symbol": "GOLD11", "ticker": "GOLD11.SA", "name": "Ouro ETF", "class": "ETF", "sector": "Ouro"},
    {"symbol": "HASH11", "ticker": "HASH11.SA", "name": "Cripto ETF", "class": "ETF", "sector": "Criptoativos"},
    {"symbol": "AAPL34", "ticker": "AAPL34.SA", "name": "Apple BDR", "class": "BDR", "sector": "Tecnologia global"},
    {"symbol": "MSFT34", "ticker": "MSFT34.SA", "name": "Microsoft BDR", "class": "BDR", "sector": "Tecnologia global"},
    {"symbol": "NVDC34", "ticker": "NVDC34.SA", "name": "NVIDIA BDR", "class": "BDR", "sector": "Tecnologia global"},
    {"symbol": "AMZO34", "ticker": "AMZO34.SA", "name": "Amazon BDR", "class": "BDR", "sector": "Consumo global"},
]
BENCHMARK_TICKER = "BOVA11.SA"
IFIX_TICKER = "IFIX.SA"


def download_terminal_b3_history() -> dict[str, Any]:
    """Download adjusted daily bars in small batches, preserving partial coverage."""
    constituents = fetch_ifix_constituents()
    fii_universe = constituents.get("rows") or []
    tickers = sorted(
        {item["ticker"] for item in ASSET_UNIVERSE}
        | {item["ticker"] for item in fii_universe}
        | {BENCHMARK_TICKER, IFIX_TICKER}
    )
    frames: dict[str, pd.DataFrame] = {}
    errors: list[str] = []
    for start in range(0, len(tickers), 8):
        batch = tickers[start:start + 8]
        data = pd.DataFrame()
        for attempt in range(2):
            try:
                data = yf.download(batch, period="4mo", interval="1d", group_by="ticker", auto_adjust=True, progress=False, threads=False, timeout=18)
                if data is not None and not data.empty:
                    break
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                time.sleep(0.4 * (attempt + 1))
        if data is None or data.empty:
            continue
        for ticker in batch:
            try:
                frame = data[ticker] if isinstance(data.columns, pd.MultiIndex) else data
                frame = frame.dropna(subset=["Close"]).copy()
                if not frame.empty:
                    frames[ticker] = frame
            except (KeyError, TypeError, ValueError):
                continue
    report = build_terminal_b3_report(frames)
    ifix_history = fetch_ifix_history()
    benchmark_source = "Yahoo Finance · histórico diário"
    if not ifix_history.empty:
        frames[IFIX_TICKER] = ifix_history
        benchmark_source = "B3 · histórico diário oficial do IFIX"
    report["fiis"] = build_fii_report(
        frames,
        fii_universe,
        ifix_ticker=IFIX_TICKER,
        constituent_source=constituents.get("source"),
        constituent_date=constituents.get("date"),
        constituent_note=constituents.get("note"),
        benchmark_source=benchmark_source,
    )
    report["errors"] = errors[-8:]
    return report


def _income_statement_rows_from_yahoo(ticker: str, period: str) -> list[dict[str, Any]]:
    statement = getattr(yf.Ticker(ticker), "income_stmt" if period == "annual" else "quarterly_income_stmt", None)
    if statement is None or statement.empty:
        return []

    def row_for(candidates: tuple[str, ...]) -> pd.Series | None:
        normalized = {str(index).strip().lower(): index for index in statement.index}
        for candidate in candidates:
            original = normalized.get(candidate.lower())
            if original is not None:
                return statement.loc[original]
        return None

    net_income = row_for((
        "Net Income",
        "Net Income Common Stockholders",
        "Net Income From Continuing Operation Net Minority Interest",
        "Net Income Continuous Operations",
        "Net Income Including Noncontrolling Interests",
    ))
    if net_income is None:
        return []
    revenue = row_for(("Total Revenue",))
    rows = []
    for date, value in net_income.items():
        if pd.isna(value):
            continue
        revenue_value = revenue.get(date) if revenue is not None else None
        rows.append({
            "endDate": pd.Timestamp(date).date().isoformat(),
            "netIncome": float(value),
            "totalRevenue": float(revenue_value) if revenue_value is not None and pd.notna(revenue_value) else None,
            "consolidationType": None,
        })
    return rows


def fetch_income_statement(symbol: str, ticker: str, period: str, api_key: str = "") -> tuple[list[dict[str, Any]], str, str | None]:
    """Prefer Brapi's reported DRE; fall back to Yahoo statements when available."""
    source_note = None
    try:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        response = requests.get(
            "https://brapi.dev/api/v2/stocks/income-statement",
            params={"symbols": symbol, "period": period},
            headers=headers,
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
        result = next((
            item for item in payload.get("results", [])
            if str(item.get("requestedSymbol") or item.get("symbol") or "").upper() == symbol.upper()
        ), None)
        rows = result.get("data", []) if isinstance(result, dict) else []
        rows = [row for row in rows if isinstance(row, dict) and row.get("endDate") and row.get("netIncome") is not None]
        if rows:
            return rows, "Brapi · DRE", None
        source_note = "A Brapi não retornou DRE para este ativo/período."
    except requests.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        source_note = f"Brapi indisponível{f' (HTTP {status})' if status else ''}; tentando Yahoo Finance."
    except (AttributeError, TypeError, ValueError, KeyError):
        source_note = "Resposta da Brapi sem formato de DRE esperado; tentando Yahoo Finance."

    try:
        rows = _income_statement_rows_from_yahoo(ticker, period)
        if rows:
            return rows, "Yahoo Finance · demonstração anual" if period == "annual" else "Yahoo Finance · demonstração trimestral", source_note
    except Exception:
        pass
    return [], "", source_note or "DRE não disponível nas fontes consultadas."


def build_profit_price_series(
    income_rows: list[dict[str, Any]],
    price_history: pd.DataFrame,
    *,
    period: str,
) -> dict[str, Any]:
    """Align each reported net income with the last market close on/before period end."""
    if not income_rows:
        return {"rows": [], "consolidation": None}

    valid_rows = []
    for raw in income_rows:
        if not isinstance(raw, dict):
            continue
        try:
            end_date = pd.Timestamp(raw.get("endDate")).normalize().tz_localize(None)
            net_income = float(raw.get("netIncome"))
            if not math.isfinite(net_income):
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        revenue = _finite(raw.get("totalRevenue"))
        consolidation = str(raw.get("consolidationType") or "").strip().lower() or None
        valid_rows.append({
            "date": end_date,
            "net_income": net_income,
            "revenue": revenue,
            "consolidation": consolidation,
        })

    types = {row["consolidation"] for row in valid_rows if row["consolidation"]}
    selected_type = "consolidated" if "consolidated" in types else ("individual" if "individual" in types else None)
    if selected_type:
        valid_rows = [row for row in valid_rows if row["consolidation"] == selected_type]

    close = pd.Series(dtype=float)
    if isinstance(price_history, pd.DataFrame) and "Close" in price_history.columns:
        close = pd.to_numeric(price_history["Close"], errors="coerce").dropna()
        index = pd.DatetimeIndex(pd.to_datetime(close.index))
        if index.tz is not None:
            index = index.tz_localize(None)
        close.index = index.normalize()
        close = close[~close.index.duplicated(keep="last")].sort_index()

    rows = []
    for item in sorted(valid_rows, key=lambda row: row["date"]):
        price = None
        price_date = None
        if not close.empty:
            position = close.index.searchsorted(item["date"], side="right") - 1
            if position >= 0:
                price_date = close.index[position]
                price = float(close.iloc[position])
        rows.append({
            "period_end": item["date"].date().isoformat(),
            "period_label": item["date"].strftime("%Y" if period == "annual" else "%Y-%m"),
            "net_income": item["net_income"],
            "revenue": item["revenue"],
            "net_margin": item["net_income"] / item["revenue"] * 100 if item["revenue"] else None,
            "price": price,
            "price_date": price_date.date().isoformat() if price_date is not None else None,
        })

    previous_by_comparable_period: dict[tuple[int, int | None], float] = {}
    for row in rows:
        date = pd.Timestamp(row["period_end"])
        quarter = date.quarter if period == "quarterly" else None
        prior = previous_by_comparable_period.get((date.year - 1, quarter))
        row["net_income_yoy"] = (row["net_income"] / prior - 1) * 100 if prior not in (None, 0) else None
        previous_by_comparable_period[(date.year, quarter)] = row["net_income"]

    return {"rows": rows, "consolidation": selected_type}


def download_profit_vs_price(symbol: str, ticker: str, period: str = "annual", api_key: str = "") -> dict[str, Any]:
    if period not in {"annual", "quarterly"}:
        raise ValueError("period deve ser annual ou quarterly")
    income_rows, income_source, source_note = fetch_income_statement(symbol, ticker, period, api_key)
    if not income_rows:
        raise RuntimeError(source_note or "DRE indisponível para este ativo.")
    price_history = yf.download(
        ticker,
        period="max",
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
        timeout=18,
    )
    if price_history is None or price_history.empty:
        raise RuntimeError("Histórico de preços do Yahoo Finance indisponível.")
    if isinstance(price_history.columns, pd.MultiIndex):
        price_history.columns = price_history.columns.get_level_values(0)
    series = build_profit_price_series(income_rows, price_history, period=period)
    if not series["rows"]:
        raise RuntimeError("Não foi possível alinhar os períodos da DRE.")
    return {
        **series,
        "period": period,
        "income_source": income_source,
        "price_source": "Yahoo Finance · fechamento diário",
        "source_note": source_note,
    }


FUNDAMENTAL_MIN_PERIODS = 3
FUNDAMENTAL_STALE_DAYS = 550
GRAHAM_NUMBER_MULTIPLE = 22.5
BRAPI_PUBLIC_STATISTICS_SYMBOLS = frozenset({"PETR4", "VALE3", "ITUB4", "MGLU3"})


def _rank_percentile(value: float, peers: list[float]) -> float | None:
    valid = [item for item in peers if math.isfinite(item)]
    if not valid:
        return None
    below = sum(item < value for item in valid)
    equal = sum(item == value for item in valid)
    return (below + equal / 2) / len(valid) * 100


def _weighted_score(values: list[tuple[float | None, float]]) -> float | None:
    available = [(float(value), weight) for value, weight in values if value is not None and math.isfinite(float(value))]
    total_weight = sum(weight for _, weight in available)
    if not total_weight:
        return None
    return sum(value * weight for value, weight in available) / total_weight


def _earnings_change_index(current: float, prior: float) -> float:
    """Bounded, monotonic comparison that also handles loss-to-profit turns."""
    if prior > 0 and current > 0:
        growth = current / prior - 1
        return 50 + 50 * max(-1.0, min(1.0, growth))
    if prior > 0:
        return 0.0
    if current > 0:
        return 100.0
    if prior == 0 and current == 0:
        return 50.0
    if prior == 0:
        return 0.0
    loss_improvement = (abs(prior) - abs(current)) / abs(prior) if prior else 0.0
    return 50 + 50 * max(-1.0, min(1.0, loss_improvement))


def _fundamental_label(row: dict[str, Any]) -> str:
    if row["periods"] < FUNDAMENTAL_MIN_PERIODS:
        return "Histórico curto"
    if row["period_age_days"] is None or row["period_age_days"] > FUNDAMENTAL_STALE_DAYS:
        return "DRE desatualizada"
    if row["latest_net_income"] is not None and row["latest_net_income"] <= 0:
        return "Lucro negativo"
    if row.get("factor_coverage", 0) < 3:
        return "Dados insuficientes"
    if not row.get("comparison_ready"):
        return "Cobertura insuficiente"
    if row["score"] is None:
        return "Dados insuficientes"
    if row["score"] >= 70 and (row["profit_consistency"] or 0) >= 66.7 and (row["latest_net_margin"] is None or row["latest_net_margin"] > 0):
        return "Fundamentos fortes"
    if row["score"] < 40 or (row["latest_net_margin"] is not None and row["latest_net_margin"] < 0):
        return "Atenção fundamental"
    return "Fundamentos mistos"


def build_fundamental_screen(
    observations: list[dict[str, Any]],
    *,
    as_of: str | pd.Timestamp | None = None,
) -> dict[str, Any]:
    """Build an explainable DRE-only, sector-relative screen for B3 operating companies."""
    reference_date = pd.Timestamp(as_of or pd.Timestamp.now(tz="UTC").date()).tz_localize(None).normalize()
    rows: list[dict[str, Any]] = []
    for observation in observations:
        asset = observation.get("asset") or observation
        raw_rows = observation.get("rows") or []
        series = build_profit_price_series(raw_rows, pd.DataFrame(), period="annual")
        annual_rows = series.get("rows") or []
        # Keep one reported record per fiscal year, preferring the latest period date.
        by_year: dict[int, dict[str, Any]] = {}
        for item in annual_rows:
            year = pd.Timestamp(item["period_end"]).year
            if year not in by_year or item["period_end"] > by_year[year]["period_end"]:
                by_year[year] = item
        annual_rows = [by_year[year] for year in sorted(by_year)]
        recent = annual_rows[-3:]
        latest = recent[-1] if recent else {}
        prior = recent[-2] if len(recent) >= 2 else {}
        latest_income = _finite(latest.get("net_income"))
        latest_revenue = _finite(latest.get("revenue"))
        latest_margin = latest_income / latest_revenue * 100 if latest_income is not None and latest_revenue is not None and latest_revenue > 0 else None
        prior_income = _finite(prior.get("net_income"))
        prior_revenue = _finite(prior.get("revenue"))
        prior_margin = prior_income / prior_revenue * 100 if prior_income is not None and prior_revenue is not None and prior_revenue > 0 else None
        income_delta_index = _earnings_change_index(latest_income, prior_income) if latest_income is not None and prior_income is not None else None
        income_growth = (latest_income / prior_income - 1) * 100 if latest_income is not None and prior_income is not None and prior_income > 0 else None
        revenue_growth = (latest_revenue / prior_revenue - 1) * 100 if latest_revenue is not None and prior_revenue is not None and prior_revenue > 0 else None
        margin_change = latest_margin - prior_margin if latest_margin is not None and prior_margin is not None else None
        positive_periods = sum(1 for item in recent if item.get("net_income") is not None and item["net_income"] > 0)
        consistency = positive_periods / len(recent) * 100 if recent else None
        factor_coverage = sum(value is not None for value in (consistency, latest_margin, income_delta_index, revenue_growth, margin_change))
        period_age = None
        if latest.get("period_end"):
            period_age = (reference_date - pd.Timestamp(latest["period_end"]).normalize()).days
        asset_info = {
            "symbol": str(asset.get("symbol") or ""),
            "ticker": str(asset.get("ticker") or ""),
            "name": str(asset.get("name") or asset.get("symbol") or ""),
            "sector": str(asset.get("sector") or "Sem setor"),
            "income_source": str(observation.get("source") or "Fonte não identificada"),
            "source_note": observation.get("source_note"),
            "consolidation": series.get("consolidation"),
            "periods": len(annual_rows),
            "recent_periods": [item.get("period_end") for item in recent],
            "annual_history": [
                {
                    "period_end": item.get("period_end"),
                    "revenue": _finite(item.get("revenue")),
                    "net_income": _finite(item.get("net_income")),
                }
                for item in annual_rows
            ],
            "latest_period": latest.get("period_end"),
            "period_age_days": period_age if period_age is not None and period_age >= 0 else None,
            "latest_net_income": latest_income,
            "prior_net_income": prior_income,
            "latest_revenue": latest_revenue,
            "latest_net_margin": latest_margin,
            "income_growth_yoy": income_growth,
            "revenue_growth_yoy": revenue_growth,
            "income_change_index": income_delta_index,
            "margin_change_pp": margin_change,
            "profit_consistency": consistency,
            "factor_coverage": factor_coverage,
            "_rankable": len(annual_rows) >= FUNDAMENTAL_MIN_PERIODS and factor_coverage >= 3 and period_age is not None and 0 <= period_age <= FUNDAMENTAL_STALE_DAYS,
        }
        rows.append(asset_info)

    ranked_rows = [row for row in rows if row["_rankable"]]
    metric_keys = ("profit_consistency", "latest_net_margin", "income_change_index", "revenue_growth_yoy", "margin_change_pp")
    comparison_ready = len(ranked_rows) >= 3
    for row in ranked_rows:
        row["comparison_ready"] = comparison_ready
        sector_peers = [peer for peer in ranked_rows if peer["sector"] == row["sector"]]
        row["comparison_basis"] = "Setor" if len(sector_peers) >= 3 else "Universo B3"
        for metric in metric_keys:
            sector_values = [peer[metric] for peer in sector_peers if peer.get(metric) is not None]
            universe_values = [peer[metric] for peer in ranked_rows if peer.get(metric) is not None]
            pool = sector_values if len(sector_values) >= 3 else universe_values
            value = row.get(metric)
            row[f"{metric}_percentile"] = _rank_percentile(float(value), [float(item) for item in pool]) if value is not None else None

        quality = _weighted_score([
            (row.get("profit_consistency_percentile"), 0.55),
            (row.get("latest_net_margin_percentile"), 0.45),
        ])
        growth = _weighted_score([
            (row.get("income_change_index_percentile"), 0.60),
            (row.get("revenue_growth_yoy_percentile"), 0.40),
        ])
        trajectory = _weighted_score([
            (row.get("margin_change_pp_percentile"), 0.65),
            (100.0 if row.get("latest_net_income") is not None and row["latest_net_income"] > 0 else 0.0, 0.35),
        ])
        row["quality_score"] = quality
        row["growth_score"] = growth
        row["trajectory_score"] = trajectory
        row["score"] = _weighted_score([(quality, 0.40), (growth, 0.35), (trajectory, 0.25)])
        if not comparison_ready:
            row.update({"quality_score": None, "growth_score": None, "trajectory_score": None, "score": None})

    for row in rows:
        if not row.get("_rankable"):
            row.update({"comparison_basis": "Sem pares suficientes", "quality_score": None, "growth_score": None, "trajectory_score": None, "score": None, "comparison_ready": comparison_ready})
        row["classification"] = _fundamental_label(row)
        drivers = []
        if row.get("profit_consistency") is not None:
            drivers.append(f"Lucro positivo em {int(round(row['profit_consistency'] / 100 * min(row['periods'], 3)))}/{min(row['periods'], 3)} últimos exercícios")
        if row.get("latest_net_margin") is not None:
            drivers.append(f"Margem líquida {row['latest_net_margin']:+.1f}%")
        if row.get("income_growth_yoy") is not None:
            drivers.append(f"Lucro {row['income_growth_yoy']:+.1f}% a/a")
        elif row.get("income_change_index") is not None:
            current = row.get("latest_net_income") or 0
            prior_income = row.get("prior_net_income") or 0
            if current > 0 and prior_income <= 0:
                drivers.append("Lucro saiu de prejuízo para positivo")
            elif current <= 0 and prior_income > 0:
                drivers.append("Lucro virou prejuízo")
            elif current <= 0 and prior_income <= 0 and abs(current) < abs(prior_income):
                drivers.append("Prejuízo anual diminuiu")
            elif current <= 0 and prior_income <= 0:
                drivers.append("Prejuízo anual aumentou ou permaneceu")
        if row.get("revenue_growth_yoy") is not None:
            drivers.append(f"Receita {row['revenue_growth_yoy']:+.1f}% a/a")
        if row.get("margin_change_pp") is not None:
            drivers.append(f"Margem mudou {row['margin_change_pp']:+.1f} p.p.")
        row["drivers"] = drivers
        row.pop("_rankable", None)
        row.pop("comparison_ready", None)

    rows.sort(key=lambda row: (row.get("score") is not None, row.get("score") if row.get("score") is not None else -1), reverse=True)
    return {
        "rows": rows,
        "coverage": {"available": len(ranked_rows), "universe": len(rows)},
        "favorable": sum(row["classification"] == "Fundamentos fortes" for row in rows),
        "attention": sum(row["classification"] in {"Atenção fundamental", "Lucro negativo"} for row in rows),
        "as_of": reference_date.date().isoformat(),
        "model": "DRE anual · percentis setoriais/universo",
    }


def download_fundamental_screen(api_key: str = "", *, as_of: str | pd.Timestamp | None = None) -> dict[str, Any]:
    """Collect annual DREs on demand for the stock universe and score available data."""
    observations = []
    errors = []
    assets = [item for item in ASSET_UNIVERSE if item.get("class") == "Ação"]
    for asset in assets:
        try:
            income_rows, source, note = fetch_income_statement(asset["symbol"], asset["ticker"], "annual", api_key)
            observations.append({"asset": asset, "rows": income_rows, "source": source, "source_note": note})
            if not income_rows:
                errors.append(f"{asset['symbol']}: DRE indisponível")
        except Exception as exc:
            observations.append({"asset": asset, "rows": [], "source": "", "source_note": type(exc).__name__})
            errors.append(f"{asset['symbol']}: {type(exc).__name__}")
    result = build_fundamental_screen(observations, as_of=as_of)
    result["errors"] = errors
    result["sources"] = sorted({row["income_source"] for row in result["rows"] if row.get("income_source") and row["income_source"] != "Fonte não identificada"})
    result["updated_at"] = pd.Timestamp.now(tz="UTC").isoformat()
    return result


def build_b3_fundamental_quality_screen(
    fundamental_data: dict[str, Any], dcf_data: dict[str, Any],
) -> dict[str, Any]:
    """Join existing annual DRE and CVM DFP data for the additive quality quant."""
    dre_by_symbol = {row.get("symbol"): row for row in fundamental_data.get("rows") or []}
    cvm_by_symbol = {row.get("symbol"): row for row in dcf_data.get("rows") or []}
    observations = []
    for asset in (item for item in ASSET_UNIVERSE if item.get("class") == "Ação"):
        symbol = asset["symbol"]
        dre_row = dre_by_symbol.get(symbol) or {}
        cvm_row = cvm_by_symbol.get(symbol) or {}
        dre_history = dre_row.get("annual_history") or []
        cvm_history = cvm_row.get("history") or []
        cvm_by_year = {int(item["year"]): item for item in cvm_history if item.get("year") is not None}
        dre_by_year = {
            pd.Timestamp(item["period_end"]).year: item
            for item in dre_history if item.get("period_end")
        }
        years = sorted(set(dre_by_year) | set(cvm_by_year))
        history = []
        for year in years:
            dre = dre_by_year.get(year) or {}
            cvm = cvm_by_year.get(year) or {}
            history.append({
                "year": year,
                "period_end": dre.get("period_end") or f"{year}-12-31",
                "revenue": dre.get("revenue"),
                "net_income": dre.get("net_income"),
                "operating_cash_flow": cvm.get("operating_cash_flow"),
                "capex_cash_flow": cvm.get("capex_cash_flow"),
                "fcf_proxy": cvm.get("fcf_proxy"),
                "assets": cvm.get("assets"),
                "equity": cvm.get("equity"),
                "cash": cvm.get("cash"),
                "debt": cvm.get("debt"),
                "net_debt": cvm.get("net_debt"),
            })
        observations.append({
            "asset": asset,
            "source": "DRE pública + CVM DFP consolidada",
            "history": history,
        })
    result = build_fundamental_quality_screen(observations)
    result["source"] = "DRE pública + CVM · demonstrações anuais"
    result["updated_at"] = max(
        (value for value in (fundamental_data.get("updated_at"), dcf_data.get("updated_at")) if value),
        default=None,
    )
    result["errors"] = (fundamental_data.get("errors") or []) + (dcf_data.get("errors") or [])
    return result


def _first_finite(mapping: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = _finite(mapping.get(key))
        if value is not None:
            return value
    return None


def _valuation_fields_from_brapi(symbol: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    result = next((
        item for item in (payload.get("results") or [])
        if str(item.get("requestedSymbol") or item.get("symbol") or "").upper() == symbol.upper()
    ), None)
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return None
    market_cap = _first_finite(data, "marketCap")
    shares = _first_finite(data, "sharesOutstanding")
    price = market_cap / shares if market_cap is not None and shares is not None and shares > 0 else None
    return {
        "eps": _first_finite(data, "trailingEps", "earningsPerShare"),
        "bvps": _first_finite(data, "bookValue", "bookValuePerShare"),
        "price": price,
        "price_basis": "Brapi · último fechamento implícito (market cap / ações)",
        "reference_period": data.get("mostRecentQuarter") or data.get("lastFiscalYearEnd"),
        "source_timestamp": payload.get("requestedAt"),
        "source": "Brapi · estatísticas públicas",
    }


def fetch_valuation_inputs(asset: dict[str, str]) -> dict[str, Any]:
    """Read EPS/BVPS from free public Brapi examples or the existing Yahoo fallback."""
    symbol = str(asset.get("symbol") or "").upper()
    brapi_note = None
    if symbol in BRAPI_PUBLIC_STATISTICS_SYMBOLS:
        try:
            response = requests.get(
                "https://brapi.dev/api/v2/stocks/statistics",
                params={"symbols": symbol, "mode": "current"},
                timeout=10,
            )
            response.raise_for_status()
            parsed = _valuation_fields_from_brapi(symbol, response.json())
            if parsed and parsed.get("eps") is not None and parsed.get("bvps") is not None:
                return {"symbol": symbol, **parsed}
            brapi_note = "Brapi sem LPA/VPA completo; usado fallback Yahoo Finance."
        except (requests.RequestException, TypeError, ValueError, AttributeError) as exc:
            brapi_note = f"Brapi indisponível ({type(exc).__name__}); usado fallback Yahoo Finance."

    try:
        info = yf.Ticker(asset["ticker"]).info or {}
        price = _first_finite(info, "currentPrice", "regularMarketPrice", "previousClose")
        market_cap = _first_finite(info, "marketCap")
        shares = _first_finite(info, "sharesOutstanding")
        if price is None and market_cap is not None and shares is not None and shares > 0:
            price = market_cap / shares
        market_time = info.get("regularMarketTime")
        price_timestamp = None
        if market_time is not None:
            try:
                price_timestamp = pd.to_datetime(int(market_time), unit="s", utc=True).isoformat()
            except (TypeError, ValueError, OverflowError):
                price_timestamp = None
        return {
            "symbol": symbol,
            "eps": _first_finite(info, "trailingEps", "earningsPerShare"),
            "bvps": _first_finite(info, "bookValue", "bookValuePerShare"),
            "price": price,
            "price_basis": "Yahoo Finance · cotação informada" if price is not None else "Preço indisponível",
            "reference_period": info.get("mostRecentQuarter") or info.get("lastFiscalYearEnd"),
            "source_timestamp": price_timestamp,
            "source": "Yahoo Finance · estatísticas",
            "source_note": brapi_note,
        }
    except Exception as exc:
        return {
            "symbol": symbol,
            "eps": None,
            "bvps": None,
            "price": None,
            "price_basis": "Preço indisponível",
            "reference_period": None,
            "source_timestamp": None,
            "source": "",
            "source_note": f"Estatísticas indisponíveis ({type(exc).__name__})." + (f" {brapi_note}" if brapi_note else ""),
        }


def build_graham_valuation_screen(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate Graham references and peer-relative value scores without fabricating inputs."""
    rows = []
    for observation in observations:
        asset = observation.get("asset") or observation
        eps = _finite(observation.get("eps"))
        bvps = _finite(observation.get("bvps"))
        price = _finite(observation.get("price"))
        graham_price = math.sqrt(GRAHAM_NUMBER_MULTIPLE * eps * bvps) if eps is not None and bvps is not None and eps > 0 and bvps > 0 else None
        pe = price / eps if price is not None and eps is not None and price > 0 and eps > 0 else None
        pb = price / bvps if price is not None and bvps is not None and price > 0 and bvps > 0 else None
        safety_margin = (1 - price / graham_price) * 100 if price is not None and graham_price is not None and price > 0 else None
        rows.append({
            "symbol": str(observation.get("symbol") or asset.get("symbol") or ""),
            "ticker": str(asset.get("ticker") or ""),
            "name": str(asset.get("name") or observation.get("symbol") or ""),
            "sector": str(asset.get("sector") or "Sem setor"),
            "eps": eps,
            "bvps": bvps,
            "price": price,
            "graham_price": graham_price,
            "graham_discount_pct": safety_margin,
            "graham_upside_pct": (graham_price / price - 1) * 100 if price is not None and graham_price is not None and price > 0 else None,
            "pe": pe,
            "pb": pb,
            "reference_period": observation.get("reference_period"),
            "price_basis": observation.get("price_basis") or "Preço indisponível",
            "source_timestamp": observation.get("source_timestamp"),
            "source": observation.get("source") or "Fonte indisponível",
            "source_note": observation.get("source_note"),
            "_graham_valid": graham_price is not None and price is not None and price > 0,
        })

    metric_specs = (
        ("graham_discount_pct", True, 0.60),
        ("pe", False, 0.20),
        ("pb", False, 0.20),
    )
    score_rows = [row for row in rows if row["_graham_valid"]]
    enough_comparison = len(score_rows) >= 3
    for row in rows:
        percentiles = {}
        for metric, higher_is_cheaper, _ in metric_specs:
            value = row.get(metric)
            sector_rows = [peer for peer in score_rows if peer["sector"] == row["sector"] and peer.get(metric) is not None]
            universe_rows = [peer for peer in score_rows if peer.get(metric) is not None]
            peers = sector_rows if len(sector_rows) >= 3 else universe_rows
            pct = _rank_percentile(float(value), [float(peer[metric]) for peer in peers]) if value is not None and peers else None
            percentiles[metric] = pct if higher_is_cheaper or pct is None else 100 - pct
        available_factors = [(percentiles[metric], weight) for metric, _, weight in metric_specs if percentiles[metric] is not None]
        row["valuation_score"] = _weighted_score(available_factors) if enough_comparison and len(available_factors) >= 2 else None
        if row["eps"] is None or row["bvps"] is None:
            row["graham_status"] = "LPA/VPA indisponível"
        elif row["eps"] <= 0:
            row["graham_status"] = "LPA não positivo"
        elif row["bvps"] <= 0:
            row["graham_status"] = "VPA não positivo"
        elif row["price"] is None or row["price"] <= 0:
            row["graham_status"] = "Preço indisponível"
        elif row["graham_discount_pct"] > 0:
            row["graham_status"] = "Preço abaixo do Graham"
        else:
            row["graham_status"] = "Preço acima do Graham"
        row["valuation_factors"] = sum(value is not None for value in percentiles.values())
        row.pop("_graham_valid", None)

    rows.sort(key=lambda row: (row.get("valuation_score") is not None, row.get("valuation_score") if row.get("valuation_score") is not None else -1), reverse=True)
    return {
        "rows": rows,
        "coverage": {"graham": sum(row.get("graham_price") is not None for row in rows), "universe": len(rows), "scored": sum(row.get("valuation_score") is not None for row in rows)},
        "below_graham": sum(row.get("graham_discount_pct") is not None and row["graham_discount_pct"] > 0 for row in rows),
        "above_graham": sum(row.get("graham_discount_pct") is not None and row["graham_discount_pct"] <= 0 for row in rows),
        "sources": sorted({row["source"] for row in rows if row.get("source") and row["source"] != "Fonte indisponível"}),
        "updated_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "formula": "Graham Number = sqrt(22.5 × LPA × VPA)",
    }


def download_graham_valuation_screen() -> dict[str, Any]:
    """Collect no-cost valuation inputs on demand; Brapi public sample, Yahoo fallback."""
    observations = []
    errors = []
    assets = [item for item in ASSET_UNIVERSE if item.get("class") == "Ação"]
    for asset in assets:
        try:
            item = fetch_valuation_inputs(asset)
            observations.append({"asset": asset, **item})
            missing = []
            if item.get("eps") is None:
                missing.append("LPA")
            if item.get("bvps") is None:
                missing.append("VPA")
            if item.get("price") is None:
                missing.append("preço")
            if missing:
                errors.append(f"{asset['symbol']}: {', '.join(missing)} indisponível")
        except Exception as exc:
            observations.append({"asset": asset, "symbol": asset["symbol"], "source_note": type(exc).__name__})
            errors.append(f"{asset['symbol']}: {type(exc).__name__}")
    result = build_graham_valuation_screen(observations)
    result["errors"] = errors
    return result


def _valid_closes(frame: pd.DataFrame) -> pd.Series:
    if frame is None or frame.empty or "Close" not in frame:
        return pd.Series(dtype=float)
    close = pd.to_numeric(frame["Close"], errors="coerce")
    return close[close > 0].dropna()


def _return(close: pd.Series, sessions: int) -> float | None:
    if len(close) <= sessions:
        return None
    base, latest = float(close.iloc[-sessions - 1]), float(close.iloc[-1])
    return (latest / base - 1) * 100 if base > 0 else None


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _positive_breadth(values: list[float]) -> float | None:
    return sum(value > 0 for value in values) / len(values) * 100 if values else None


def _positive_leader_share(values: list[float]) -> float | None:
    positive = sorted((value for value in values if value > 0), reverse=True)
    total = sum(positive)
    return sum(positive[:2]) / total * 100 if total > 0 else None


def build_terminal_b3_report(frames: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """Calculate comparable 5/21-session returns, sector breadth and relative strength."""
    benchmark_close = _valid_closes(frames.get(BENCHMARK_TICKER))
    benchmark_5d, benchmark_21d = _return(benchmark_close, 5), _return(benchmark_close, 21)
    rows: list[dict[str, Any]] = []
    for asset in ASSET_UNIVERSE:
        frame = frames.get(asset["ticker"])
        close = _valid_closes(frame)
        if close.empty:
            continue
        last_date = pd.Timestamp(close.index[-1]).date().isoformat()
        volume = pd.to_numeric(frame.get("Volume", pd.Series(dtype=float)), errors="coerce").dropna()
        volume_ratio = None
        if len(volume) >= 21:
            baseline = float(volume.iloc[-21:-1].median())
            if baseline > 0:
                volume_ratio = float(volume.iloc[-1]) / baseline
        ret5, ret21 = _return(close, 5), _return(close, 21)
        ret1 = _return(close, 1)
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
        if volume_ratio is not None and volume_ratio >= 1.5 and ret1 is not None and ret1 > 0:
            volume_signal = "Confirma alta"
        elif volume_ratio is not None and volume_ratio >= 1.5 and ret1 is not None and ret1 < 0:
            volume_signal = "Confirma queda"
        else:
            volume_signal = "Sem confirmação"
        rows.append({
            **asset,
            "price": price,
            "date": last_date,
            "return_1d": ret1,
            "return_5d": ret5,
            "return_21d": ret21,
            "relative_5d": ret5 - benchmark_5d if ret5 is not None and benchmark_5d is not None else None,
            "relative_21d": ret21 - benchmark_21d if ret21 is not None and benchmark_21d is not None else None,
            "volume_ratio": volume_ratio,
            "volume_signal": volume_signal,
            "ma20": ma20,
            "ma50": ma50,
            "trend": trend,
        })

    sectors = []
    sector_names = sorted({r["sector"] for r in rows if r["class"] == "Ação"})
    for sector in sector_names:
        members = [r for r in rows if r["sector"] == sector and r["class"] == "Ação"]
        weekly = [r["return_5d"] for r in members if r["return_5d"] is not None]
        monthly = [r["return_21d"] for r in members if r["return_21d"] is not None]
        weekly_relative = [r["relative_5d"] for r in members if r["relative_5d"] is not None]
        monthly_relative = [r["relative_21d"] for r in members if r["relative_21d"] is not None]
        if weekly and monthly:
            weekly_avg, monthly_avg = _mean(weekly), _mean(monthly)
            if weekly_avg > 0 and monthly_avg > 0:
                regime = "Força persistente"
            elif weekly_avg < 0 and monthly_avg < 0:
                regime = "Fraqueza persistente"
            elif weekly_avg > 0 > monthly_avg:
                regime = "Recuperação de curto prazo"
            elif weekly_avg < 0 < monthly_avg:
                regime = "Perda de força"
            else:
                regime = "Misto"
        else:
            regime = "Histórico insuficiente"
        sectors.append({
            "sector": sector,
            "assets": len(members),
            "observations_5d": len(weekly),
            "observations_21d": len(monthly),
            "weekly": _mean(weekly),
            "monthly": _mean(monthly),
            "weekly_relative": _mean(weekly_relative),
            "monthly_relative": _mean(monthly_relative),
            "weekly_breadth": _positive_breadth(weekly),
            "monthly_breadth": _positive_breadth(monthly),
            "weekly_leader_share": _positive_leader_share(weekly),
            "monthly_leader_share": _positive_leader_share(monthly),
            "weekly_participation": (
                "Ampla" if _positive_breadth(weekly) is not None and _positive_breadth(weekly) >= 60
                else "Estreita" if _positive_breadth(weekly) is not None and _positive_breadth(weekly) <= 40
                else "Mista" if weekly else "Sem dados"
            ),
            "regime": regime,
        })
    sectors.sort(key=lambda row: row["weekly"] if row["weekly"] is not None else -math.inf, reverse=True)
    dates = [r["date"] for r in rows]
    available_tickers = {r["ticker"] for r in rows}
    missing_assets = [item["symbol"] for item in ASSET_UNIVERSE if item["ticker"] not in available_tickers]
    stocks = [row for row in rows if row["class"] == "Ação"]
    weekly_stock_returns = [row["return_5d"] for row in stocks if row["return_5d"] is not None]
    monthly_stock_returns = [row["return_21d"] for row in stocks if row["return_21d"] is not None]
    return {
        "rows": rows,
        "sectors": sectors,
        "updated_at": pd.Timestamp.now(tz="America/Sao_Paulo").strftime("%d/%m/%Y %H:%M:%S"),
        "latest_session": max(dates) if dates else None,
        "benchmark": {"symbol": "BOVA11", "weekly": benchmark_5d, "monthly": benchmark_21d},
        "coverage": {"available": len(rows), "universe": len(ASSET_UNIVERSE)},
        "missing_assets": missing_assets,
        "market_breadth": {
            "weekly": _positive_breadth(weekly_stock_returns),
            "monthly": _positive_breadth(monthly_stock_returns),
            "weekly_leader_share": _positive_leader_share(weekly_stock_returns),
            "monthly_leader_share": _positive_leader_share(monthly_stock_returns),
            "stocks_weekly": len(weekly_stock_returns),
            "stocks_monthly": len(monthly_stock_returns),
        },
    }


def build_sector_rotation_figure(sectors: list[dict[str, Any]], mode: str = "2d"):
    """Build a 2D/3D sector map from existing BOVA-relative returns and breadth."""
    import plotly.graph_objects as go

    if mode not in {"2d", "3d"}:
        raise ValueError("mode deve ser 2d ou 3d")
    valid = [
        row for row in (sectors or [])
        if _finite(row.get("weekly_relative")) is not None
        and _finite(row.get("monthly_relative")) is not None
        and (mode == "2d" or _finite(row.get("weekly_breadth")) is not None)
    ]
    figure = go.Figure()
    regime_colors = {
        "Força persistente": "#38c995",
        "Fraqueza persistente": "#f05e68",
        "Recuperação de curto prazo": "#45b8e8",
        "Perda de força": "#f0aa46",
        "Misto": "#a4afbb",
        "Histórico insuficiente": "#748394",
    }
    for regime, color in regime_colors.items():
        members = [row for row in valid if row.get("regime") == regime]
        if not members:
            continue
        custom = [[
            row["sector"],
            f"{float(row['weekly']):+.2f}%" if row.get("weekly") is not None else "—",
            f"{float(row['monthly']):+.2f}%" if row.get("monthly") is not None else "—",
            f"{float(row['weekly_relative']):+.2f} p.p.",
            f"{float(row['monthly_relative']):+.2f} p.p.",
            f"{float(row['weekly_breadth']):.0f}%" if row.get("weekly_breadth") is not None else "—",
            str(row.get("observations_5d", 0)),
            str(row.get("assets", 0)),
            f"{float(row['weekly_leader_share']):.0f}%" if row.get("weekly_leader_share") is not None else "—",
        ] for row in members]
        marker_sizes = [max(11, min(26, 9 + 3 * math.sqrt(max(1, int(row.get("observations_5d") or 1))))) for row in members]
        common = {
            "name": regime,
            "text": [row["sector"] for row in members],
            "customdata": custom,
            "marker": {"size": marker_sizes, "color": color, "opacity": 0.9, "line": {"color": "#111820", "width": 1}},
        }
        if mode == "3d":
            figure.add_trace(go.Scatter3d(
                **common,
                x=[float(row["monthly_relative"]) for row in members],
                y=[float(row["weekly_relative"]) for row in members],
                z=[float(row["weekly_breadth"]) for row in members],
                mode="markers+text",
                textposition="top center",
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>Regime: %{fullData.name}<br>"
                    "Retorno setor · 5p: %{customdata[1]}<br>Retorno setor · 21p: %{customdata[2]}<br>"
                    "Força vs BOVA · 5p: %{customdata[3]}<br>Força vs BOVA · 21p: %{customdata[4]}<br>"
                    "Papéis positivos · 5p: %{customdata[5]}<br>Dados válidos: %{customdata[6]}/%{customdata[7]}<br>"
                    "Concentração top 2: %{customdata[8]}<extra></extra>"
                ),
            ))
        else:
            figure.add_trace(go.Scatter(
                **common,
                x=[float(row["monthly_relative"]) for row in members],
                y=[float(row["weekly_relative"]) for row in members],
                mode="markers+text",
                textposition="top center",
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>Regime: %{fullData.name}<br>"
                    "Retorno setor · 5p: %{customdata[1]}<br>Retorno setor · 21p: %{customdata[2]}<br>"
                    "Força vs BOVA · 5p: %{customdata[3]}<br>Força vs BOVA · 21p: %{customdata[4]}<br>"
                    "Papéis positivos · 5p: %{customdata[5]}<br>Dados válidos: %{customdata[6]}/%{customdata[7]}<br>"
                    "Concentração top 2: %{customdata[8]}<extra></extra>"
                ),
            ))

    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0d141b",
        font={"color": "#dce5ed", "size": 12},
        height=590 if mode == "3d" else 520,
        margin={"l": 8, "r": 8, "t": 20, "b": 12},
        legend={"orientation": "h", "y": 1.02, "x": 0},
        hoverlabel={"bgcolor": "#111a22", "font": {"color": "#edf3f8"}},
        uirevision=f"terminal-b3-sector-{mode}",
    )
    if mode == "3d":
        figure.update_layout(scene={
            "xaxis": {"title": "Força relativa · 21 pregões (p.p. vs BOVA11)", "showbackground": False, "zeroline": True, "zerolinecolor": "#66717c", "gridcolor": "#27323d"},
            "yaxis": {"title": "Força relativa · 5 pregões (p.p. vs BOVA11)", "showbackground": False, "zeroline": True, "zerolinecolor": "#66717c", "gridcolor": "#27323d"},
            "zaxis": {"title": "Ações positivas · 5 pregões (%)", "range": [0, 100], "showbackground": False, "gridcolor": "#27323d"},
            "aspectratio": {"x": 1.2, "y": 1.0, "z": 0.9},
            "camera": {"eye": {"x": 1.5, "y": 1.55, "z": 1.15}},
        })
    else:
        figure.update_xaxes(
            title="Força relativa · 21 pregões (p.p. vs BOVA11)",
            zeroline=True, zerolinecolor="#8793a0", gridcolor="#27323d", ticksuffix=" p.p.",
        )
        figure.update_yaxes(
            title="Força relativa · 5 pregões (p.p. vs BOVA11)",
            zeroline=True, zerolinecolor="#8793a0", gridcolor="#27323d", ticksuffix=" p.p.",
        )
    return figure


def build_asset_strength_figure(rows: list[dict[str, Any]]):
    """Build a 2D asset map; marker area encodes capped latest-volume ratio."""
    import plotly.graph_objects as go

    valid = [
        row for row in (rows or [])
        if _finite(row.get("relative_5d")) is not None and _finite(row.get("relative_21d")) is not None
    ]
    figure = go.Figure()
    trend_colors = {
        "Alta alinhada": "#35c991",
        "Baixa alinhada": "#f05e68",
        "Misto": "#e9aa48",
        "Histórico insuficiente": "#7e8b98",
    }
    class_symbols = {"Ação": "circle", "ETF": "diamond", "BDR": "square"}
    for asset_class, symbol in class_symbols.items():
        members = [row for row in valid if row.get("class") == asset_class]
        if not members:
            continue
        ratios = [_finite(row.get("volume_ratio")) for row in members]
        sizes = [12 + 5 * max(0.5, min(2.5, ratio if ratio is not None else 1.0)) for ratio in ratios]
        colors = [trend_colors.get(str(row.get("trend") or "Misto"), "#7e8b98") for row in members]
        custom = [[
            row.get("symbol", "—"), row.get("name", "—"), row.get("class", "—"), row.get("sector", "—"),
            f"{float(row['return_5d']):+.2f}%" if row.get("return_5d") is not None else "—",
            f"{float(row['return_21d']):+.2f}%" if row.get("return_21d") is not None else "—",
            f"{float(row['relative_5d']):+.2f} p.p.", f"{float(row['relative_21d']):+.2f} p.p.",
            f"{ratios[index]:.2f}x" if ratios[index] is not None else "sem dado",
            row.get("volume_signal", "Sem confirmação"), row.get("trend", "Misto"), row.get("date", "—"),
        ] for index, row in enumerate(members)]
        figure.add_trace(go.Scatter(
            x=[float(row["relative_5d"]) for row in members],
            y=[float(row["relative_21d"]) for row in members],
            mode="markers",
            name=asset_class,
            customdata=custom,
            marker={"size": sizes, "symbol": symbol, "color": colors, "opacity": 0.88, "line": {"color": "#0b1118", "width": 1}},
            hovertemplate=(
                "<b>%{customdata[0]} · %{customdata[1]}</b><br>Classe: %{customdata[2]} · Setor: %{customdata[3]}<br>"
                "Retorno: 5p %{customdata[4]} · 21p %{customdata[5]}<br>"
                "Força vs BOVA11: 5p %{customdata[6]} · 21p %{customdata[7]}<br>"
                "Volume / mediana anterior: %{customdata[8]}<br>Volume: %{customdata[9]}<br>"
                "Tendência 20/50: %{customdata[10]}<br>Última sessão: %{customdata[11]}<extra></extra>"
            ),
        ))
    for trend, color in trend_colors.items():
        figure.add_trace(go.Scatter(
            x=[None], y=[None], mode="markers", name=trend,
            marker={"size": 9, "color": color, "symbol": "circle"},
            legendgroup="trend", legendgrouptitle_text="Tendência 20/50", showlegend=True,
            hoverinfo="skip",
        ))
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0d141b",
        font={"color": "#dce5ed", "size": 12},
        height=540,
        margin={"l": 8, "r": 8, "t": 20, "b": 12},
        hovermode="closest",
        legend={"orientation": "h", "y": 1.02, "x": 0},
        hoverlabel={"bgcolor": "#111a22", "font": {"color": "#edf3f8"}},
        uirevision="terminal-b3-assets-strength",
    )
    figure.update_xaxes(title="Força relativa · 5 pregões (p.p. vs BOVA11)", zeroline=True, zerolinecolor="#8793a0", gridcolor="#27323d", ticksuffix=" p.p.")
    figure.update_yaxes(title="Força relativa · 21 pregões (p.p. vs BOVA11)", zeroline=True, zerolinecolor="#8793a0", gridcolor="#27323d", ticksuffix=" p.p.")
    return figure


def _global_quote(global_data: Any, names: set[str]) -> dict[str, Any] | None:
    if not isinstance(global_data, dict):
        return None
    categories = global_data.get("categories", global_data)
    for items in categories.values() if isinstance(categories, dict) else []:
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            symbols = {str(item.get(key) or "").upper() for key in ("symbol", "name", "source_symbol", "fallback_for")}
            if symbols & names:
                try:
                    item = dict(item)
                    item["change"] = float(item.get("change"))
                    return item
                except (TypeError, ValueError):
                    continue
    return None


def build_macro_context(global_data: Any, di_regime: Any, flow_data: Any) -> dict[str, Any]:
    """Expose existing macro and flow observations as context, never as causality."""
    quotes = {
        "DXY": _global_quote(global_data, {"DXY", "DX-Y.NYB", "DXY (DÓLAR INDEX)"}),
        "USD/BRL": _global_quote(global_data, {"USDBRL", "BRL=X", "USDBRL (COMERCIAL)"}),
        "Brent": _global_quote(global_data, {"BRENT", "BZ=F", "BRENT CRUDE OIL"}),
    }
    flow_records = flow_data.get("records", []) if isinstance(flow_data, dict) else []
    flow_records = [row for row in flow_records if isinstance(row, dict) and _finite(row.get("foreigners")) is not None]
    flow_records.sort(key=lambda row: str(row.get("date") or ""), reverse=True)
    flow_5d_thousands = sum(_finite(row.get("foreigners")) for row in flow_records[:5]) if flow_records else None
    return {
        "quotes": quotes,
        "di_regime": di_regime.get("regime") if isinstance(di_regime, dict) else None,
        "di_average_change": di_regime.get("avg_change") if isinstance(di_regime, dict) else None,
        "flow_5d_millions": flow_5d_thousands / 1000 if flow_5d_thousands is not None else None,
        "flow_latest_date": flow_records[0].get("date") if flow_records else None,
        "flow_observations": min(len(flow_records), 5),
    }


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def market_read(report: dict[str, Any]) -> list[str]:
    sectors = report.get("sectors") or []
    rows = report.get("rows") or []
    if not rows:
        return ["Sem histórico suficiente para montar a leitura. Tente atualizar os dados mais tarde."]
    reads = []
    weekly = [s for s in sectors if s["weekly"] is not None]
    monthly = [s for s in sectors if s["monthly"] is not None]
    if weekly:
        leader, laggard = weekly[0], weekly[-1]
        reads.append(f"Na semana, {leader['sector']} lidera ({leader['weekly']:+.2f}%) e {laggard['sector']} fica atrás ({laggard['weekly']:+.2f}%).")
    if monthly:
        leader = max(monthly, key=lambda s: s["monthly"])
        reads.append(f"No mês (21 pregões), {leader['sector']} apresenta o melhor retorno médio ({leader['monthly']:+.2f}%).")
    breadth_data = report.get("market_breadth") or {}
    breadth = breadth_data.get("weekly")
    if breadth is not None:
        reads.append(f"A amplitude semanal está em {breadth:.0f}% de ações da amostra em alta; o movimento {'é amplo' if breadth >= 60 else 'é estreito' if breadth <= 40 else 'está dividido'}.")
    concentration = breadth_data.get("weekly_leader_share")
    if concentration is not None and concentration >= 60 and breadth is not None and breadth < 50:
        reads.append(f"Os ganhos semanais estão concentrados: as duas maiores variações positivas representam {concentration:.0f}% da soma dos ganhos da amostra.")
    trend_rows = [row for row in rows if row["class"] == "Ação" and row.get("trend") in {"Alta alinhada", "Baixa alinhada"}]
    if trend_rows:
        aligned = sum(row["trend"] == "Alta alinhada" for row in trend_rows) / len(trend_rows) * 100
        reads.append(f"Entre as ações com médias de 20/50 pregões disponíveis, {aligned:.0f}% está em tendência alinhada de alta; as demais estão alinhadas em baixa.")
    benchmark = report.get("benchmark") or {}
    if benchmark.get("weekly") is not None:
        reads.append(f"BOVA11, usado como referência do Ibovespa, variou {benchmark['weekly']:+.2f}% em 5 pregões.")
    if not reads:
        reads.append("A amostra carregou, mas ainda não há pregões suficientes para calcular as janelas de 5 e 21 sessões.")
    return reads
