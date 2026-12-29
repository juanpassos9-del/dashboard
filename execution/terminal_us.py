"""Deterministic US equity market and SEC fundamentals screens."""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any

import pandas as pd
import yfinance as yf

from execution.fundamental_quality_quant import build_fundamental_quality_screen
from execution.sec_company_data import SEC_TERMINAL_US_COMPANIES, fetch_sec_company_data


BENCHMARK_TICKER = "SPY"
ASSET_UNIVERSE: tuple[dict[str, str], ...] = (
    {"symbol": "AAPL", "ticker": "AAPL", "name": "Apple", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "MSFT", "ticker": "MSFT", "name": "Microsoft", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "NVDA", "ticker": "NVDA", "name": "NVIDIA", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "AVGO", "ticker": "AVGO", "name": "Broadcom", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "AMD", "ticker": "AMD", "name": "AMD", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "ORCL", "ticker": "ORCL", "name": "Oracle", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "CRM", "ticker": "CRM", "name": "Salesforce", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "IBM", "ticker": "IBM", "name": "IBM", "class": "Ação", "sector": "Tecnologia"},
    {"symbol": "GOOGL", "ticker": "GOOGL", "name": "Alphabet", "class": "Ação", "sector": "Comunicação"},
    {"symbol": "META", "ticker": "META", "name": "Meta Platforms", "class": "Ação", "sector": "Comunicação"},
    {"symbol": "NFLX", "ticker": "NFLX", "name": "Netflix", "class": "Ação", "sector": "Comunicação"},
    {"symbol": "AMZN", "ticker": "AMZN", "name": "Amazon", "class": "Ação", "sector": "Consumo discricionário"},
    {"symbol": "TSLA", "ticker": "TSLA", "name": "Tesla", "class": "Ação", "sector": "Consumo discricionário"},
    {"symbol": "HD", "ticker": "HD", "name": "Home Depot", "class": "Ação", "sector": "Consumo discricionário"},
    {"symbol": "COST", "ticker": "COST", "name": "Costco", "class": "Ação", "sector": "Consumo discricionário"},
    {"symbol": "JPM", "ticker": "JPM", "name": "JPMorgan Chase", "class": "Ação", "sector": "Financeiro"},
    {"symbol": "BAC", "ticker": "BAC", "name": "Bank of America", "class": "Ação", "sector": "Financeiro"},
    {"symbol": "GS", "ticker": "GS", "name": "Goldman Sachs", "class": "Ação", "sector": "Financeiro"},
    {"symbol": "XOM", "ticker": "XOM", "name": "Exxon Mobil", "class": "Ação", "sector": "Energia"},
    {"symbol": "CVX", "ticker": "CVX", "name": "Chevron", "class": "Ação", "sector": "Energia"},
    {"symbol": "LLY", "ticker": "LLY", "name": "Eli Lilly", "class": "Ação", "sector": "Saúde"},
    {"symbol": "JNJ", "ticker": "JNJ", "name": "Johnson & Johnson", "class": "Ação", "sector": "Saúde"},
    {"symbol": "UNH", "ticker": "UNH", "name": "UnitedHealth Group", "class": "Ação", "sector": "Saúde"},
    {"symbol": "PFE", "ticker": "PFE", "name": "Pfizer", "class": "Ação", "sector": "Saúde"},
    {"symbol": "WMT", "ticker": "WMT", "name": "Walmart", "class": "Ação", "sector": "Consumo básico"},
    {"symbol": "KO", "ticker": "KO", "name": "Coca-Cola", "class": "Ação", "sector": "Consumo básico"},
    {"symbol": "PG", "ticker": "PG", "name": "Procter & Gamble", "class": "Ação", "sector": "Consumo básico"},
    {"symbol": "CAT", "ticker": "CAT", "name": "Caterpillar", "class": "Ação", "sector": "Indústria"},
    {"symbol": "GE", "ticker": "GE", "name": "GE Aerospace", "class": "Ação", "sector": "Indústria"},
)
_SEC_COMPANY_BY_SYMBOL = {company["symbol"]: company for company in SEC_TERMINAL_US_COMPANIES}
_COMPANY_BY_SYMBOL = {
    asset["symbol"]: {**asset, **_SEC_COMPANY_BY_SYMBOL.get(asset["symbol"], {})}
    for asset in ASSET_UNIVERSE
}


def _valid_closes(frame: pd.DataFrame | None) -> pd.Series:
    if not isinstance(frame, pd.DataFrame) or frame.empty or "Close" not in frame:
        return pd.Series(dtype=float)
    close = pd.to_numeric(frame["Close"], errors="coerce")
    return close[close > 0].dropna()


def _return(close: pd.Series, sessions: int) -> float | None:
    if len(close) <= sessions:
        return None
    base, latest = float(close.iloc[-sessions - 1]), float(close.iloc[-1])
    return (latest / base - 1) * 100 if base > 0 else None


def download_terminal_us_history() -> dict[str, Any]:
    """Load adjusted daily history in batches; this is not an intraday feed."""
    tickers = sorted({item["ticker"] for item in ASSET_UNIVERSE} | {BENCHMARK_TICKER})
    frames: dict[str, pd.DataFrame] = {}
    errors: list[str] = []
    for start in range(0, len(tickers), 8):
        batch = tickers[start:start + 8]
        data = pd.DataFrame()
        for attempt in range(2):
            try:
                data = yf.download(
                    batch, period="4mo", interval="1d", group_by="ticker", auto_adjust=True,
                    progress=False, threads=False, timeout=18,
                )
                if data is not None and not data.empty:
                    break
            except Exception as exc:
                errors.append(f"{type(exc).__name__}")
                if attempt == 0:
                    time.sleep(0.4)
        if data is None or data.empty:
            continue
        for ticker in batch:
            try:
                frame = data[ticker] if isinstance(data.columns, pd.MultiIndex) else data
                if not frame.empty and "Close" in frame:
                    frames[ticker] = frame.dropna(subset=["Close"]).copy()
            except (KeyError, TypeError, ValueError):
                continue
    report = build_terminal_us_report(frames)
    report["errors"] = errors[-8:]
    return report


def build_terminal_us_report(frames: dict[str, pd.DataFrame]) -> dict[str, Any]:
    benchmark_close = _valid_closes(frames.get(BENCHMARK_TICKER))
    benchmark_5d, benchmark_21d = _return(benchmark_close, 5), _return(benchmark_close, 21)
    rows: list[dict[str, Any]] = []
    for asset in ASSET_UNIVERSE:
        frame = frames.get(asset["ticker"])
        close = _valid_closes(frame)
        if close.empty:
            continue
        ret1, ret5, ret21 = _return(close, 1), _return(close, 5), _return(close, 21)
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
        volume = pd.to_numeric(frame.get("Volume", pd.Series(dtype=float)), errors="coerce").dropna()
        volume_ratio = None
        if len(volume) >= 21 and float(volume.iloc[-21:-1].median()) > 0:
            volume_ratio = float(volume.iloc[-1]) / float(volume.iloc[-21:-1].median())
        rows.append({
            **asset,
            "price": price,
            "date": pd.Timestamp(close.index[-1]).date().isoformat(),
            "return_1d": ret1,
            "return_5d": ret5,
            "return_21d": ret21,
            "relative_5d": ret5 - benchmark_5d if ret5 is not None and benchmark_5d is not None else None,
            "relative_21d": ret21 - benchmark_21d if ret21 is not None and benchmark_21d is not None else None,
            "ma20": ma20,
            "ma50": ma50,
            "trend": trend,
            "volume_ratio": volume_ratio,
        })

    sectors = []
    for sector in sorted({row["sector"] for row in rows}):
        members = [row for row in rows if row["sector"] == sector]
        weekly = [row["return_5d"] for row in members if row["return_5d"] is not None]
        monthly = [row["return_21d"] for row in members if row["return_21d"] is not None]
        weekly_relative = [row["relative_5d"] for row in members if row["relative_5d"] is not None]
        monthly_relative = [row["relative_21d"] for row in members if row["relative_21d"] is not None]
        breadth = sum(value > 0 for value in weekly) / len(weekly) * 100 if weekly else None
        weekly_avg = sum(weekly) / len(weekly) if weekly else None
        monthly_avg = sum(monthly) / len(monthly) if monthly else None
        if weekly_avg is None or monthly_avg is None:
            regime = "Histórico insuficiente"
        elif weekly_avg > 0 and monthly_avg > 0:
            regime = "Força persistente"
        elif weekly_avg < 0 and monthly_avg < 0:
            regime = "Fraqueza persistente"
        elif weekly_avg > 0:
            regime = "Recuperação de curto prazo"
        elif monthly_avg > 0:
            regime = "Perda de força"
        else:
            regime = "Misto"
        sectors.append({
            "sector": sector,
            "assets": len(members),
            "observations_5d": len(weekly),
            "observations_21d": len(monthly),
            "weekly": weekly_avg,
            "monthly": monthly_avg,
            "weekly_relative": sum(weekly_relative) / len(weekly_relative) if weekly_relative else None,
            "monthly_relative": sum(monthly_relative) / len(monthly_relative) if monthly_relative else None,
            "weekly_breadth": breadth,
            "monthly_breadth": sum(value > 0 for value in monthly) / len(monthly) * 100 if monthly else None,
            "regime": regime,
        })
    sectors.sort(key=lambda row: row["weekly"] if row["weekly"] is not None else -math.inf, reverse=True)
    stocks = [row for row in rows if row["class"] == "Ação"]
    weekly = [row["return_5d"] for row in stocks if row["return_5d"] is not None]
    monthly = [row["return_21d"] for row in stocks if row["return_21d"] is not None]
    available = {row["ticker"] for row in rows}
    dates = [row["date"] for row in rows]
    return {
        "rows": rows,
        "sectors": sectors,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "latest_session": max(dates) if dates else None,
        "benchmark": {"symbol": "SPY", "weekly": benchmark_5d, "monthly": benchmark_21d},
        "coverage": {"available": len(rows), "universe": len(ASSET_UNIVERSE)},
        "missing_assets": [asset["symbol"] for asset in ASSET_UNIVERSE if asset["ticker"] not in available],
        "market_breadth": {
            "weekly": sum(value > 0 for value in weekly) / len(weekly) * 100 if weekly else None,
            "monthly": sum(value > 0 for value in monthly) / len(monthly) * 100 if monthly else None,
            "stocks_weekly": len(weekly),
            "stocks_monthly": len(monthly),
        },
    }


def build_sector_rotation_figure(sectors: list[dict[str, Any]], mode: str = "2d"):
    import plotly.graph_objects as go

    if mode not in {"2d", "3d"}:
        raise ValueError("mode deve ser 2d ou 3d")
    valid = [
        row for row in sectors
        if row.get("weekly_relative") is not None and row.get("monthly_relative") is not None
        and (mode == "2d" or row.get("weekly_breadth") is not None)
    ]
    fig = go.Figure()
    colors = {
        "Força persistente": "#35c991", "Fraqueza persistente": "#f05e68",
        "Recuperação de curto prazo": "#45b8e8", "Perda de força": "#f0aa46",
        "Misto": "#a4afbb", "Histórico insuficiente": "#748394",
    }
    for regime, color in colors.items():
        members = [row for row in valid if row.get("regime") == regime]
        if not members:
            continue
        shared = {
            "name": regime,
            "text": [row["sector"] for row in members],
            "mode": "markers+text",
            "textposition": "top center",
            "marker": {"size": [max(10, 8 + 2 * math.sqrt(row["assets"])) for row in members], "color": color, "opacity": 0.9},
            "customdata": [[row["weekly"], row["monthly"], row["weekly_breadth"], row["assets"]] for row in members],
            "hovertemplate": "<b>%{text}</b><br>Regime: %{fullData.name}<br>Retorno 5 pregões: %{customdata[0]:+.2f}%<br>Retorno 21 pregões: %{customdata[1]:+.2f}%<br>Ações positivas: %{customdata[2]:.0f}%<br>Empresas cobertas: %{customdata[3]}<extra></extra>",
        }
        x = [row["monthly_relative"] for row in members]
        y = [row["weekly_relative"] for row in members]
        if mode == "3d":
            fig.add_trace(go.Scatter3d(**shared, x=x, y=y, z=[row["weekly_breadth"] for row in members]))
        else:
            fig.add_trace(go.Scatter(**shared, x=x, y=y))
    fig.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0d141b",
        height=560, margin={"l": 12, "r": 12, "t": 26, "b": 12},
        legend={"orientation": "h", "y": 1.04}, uirevision=f"terminal-us-rotation-{mode}",
    )
    if mode == "3d":
        fig.update_layout(scene={
            "xaxis_title": "Força relativa · 21 pregões vs SPY (p.p.)",
            "yaxis_title": "Força relativa · 5 pregões vs SPY (p.p.)",
            "zaxis_title": "Ações positivas · 5 pregões (%)",
            "zaxis": {"range": [0, 100]},
            "camera": {"eye": {"x": 1.5, "y": 1.5, "z": 1.2}},
        })
    else:
        fig.update_xaxes(title="Força relativa · 21 pregões vs SPY (p.p.)", zeroline=True, gridcolor="#27323d")
        fig.update_yaxes(title="Força relativa · 5 pregões vs SPY (p.p.)", zeroline=True, gridcolor="#27323d")
    return fig


def build_asset_strength_figure(rows: list[dict[str, Any]]):
    import plotly.graph_objects as go

    valid = [row for row in rows if row.get("relative_5d") is not None and row.get("relative_21d") is not None]
    fig = go.Figure()
    colors = {"Alta alinhada": "#35c991", "Baixa alinhada": "#f05e68", "Misto": "#e9aa48", "Histórico insuficiente": "#7e8b98"}
    fig.add_trace(go.Scatter(
        x=[row["relative_5d"] for row in valid], y=[row["relative_21d"] for row in valid],
        mode="markers+text", text=[row["symbol"] for row in valid], textposition="top center",
        customdata=[[row["name"], row["sector"], row["return_5d"], row["return_21d"], row["trend"], row["date"]] for row in valid],
        marker={"size": 12, "color": [colors.get(row["trend"], "#a4afbb") for row in valid], "opacity": 0.9},
        hovertemplate="<b>%{text} · %{customdata[0]}</b><br>Setor: %{customdata[1]}<br>Retorno 5d: %{customdata[2]:+.2f}%<br>Retorno 21d: %{customdata[3]:+.2f}%<br>Tendência: %{customdata[4]}<br>Sessão: %{customdata[5]}<extra></extra>",
    ))
    fig.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0d141b", height=520,
        xaxis_title="Força relativa · 5 pregões vs SPY (p.p.)",
        yaxis_title="Força relativa · 21 pregões vs SPY (p.p.)",
        margin={"l": 12, "r": 12, "t": 28, "b": 12}, uirevision="terminal-us-asset-strength",
    )
    fig.add_hline(y=0, line_color="#65717d", line_dash="dot")
    fig.add_vline(x=0, line_color="#65717d", line_dash="dot")
    return fig


def _percentile(value: float, peers: list[float]) -> float | None:
    finite = [number for number in peers if math.isfinite(number)]
    return (sum(number < value for number in finite) + sum(number == value for number in finite) / 2) / len(finite) * 100 if finite else None


def build_us_profit_price_series(company: dict[str, Any], price_history: pd.DataFrame) -> list[dict[str, Any]]:
    """Align reported fiscal results only to a close at or before each report period end."""
    history = company.get("annual_history") or {}
    revenue = {str(row.get("period_end")): row.get("value") for row in history.get("revenue", [])}
    income = {str(row.get("period_end")): row.get("value") for row in history.get("net_income", [])}
    close = _valid_closes(price_history)
    index = pd.DatetimeIndex(pd.to_datetime(close.index))
    if index.tz is not None:
        index = index.tz_localize(None)
    close.index = index.normalize()
    close = close[~close.index.duplicated(keep="last")].sort_index()
    output = []
    for end_date in sorted(set(revenue) & set(income)):
        income_value, revenue_value = float(income[end_date]), float(revenue[end_date])
        period = pd.Timestamp(end_date).normalize()
        position = close.index.searchsorted(period, side="right") - 1
        market_price = float(close.iloc[position]) if position >= 0 else None
        output.append({
            "period_end": end_date,
            "period_label": period.strftime("%Y"),
            "net_income": income_value,
            "revenue": revenue_value,
            "net_margin": income_value / revenue_value * 100 if revenue_value > 0 else None,
            "price": market_price,
            "price_date": close.index[position].date().isoformat() if position >= 0 else None,
        })
    return output


def download_us_company_price_history(symbol: str) -> pd.DataFrame:
    history = yf.download(
        symbol, period="max", interval="1d", auto_adjust=True, actions=False,
        progress=False, threads=False, timeout=18,
    )
    if isinstance(history.columns, pd.MultiIndex):
        history.columns = history.columns.get_level_values(0)
    if history is None or history.empty or "Close" not in history:
        raise RuntimeError("Histórico diário da empresa indisponível no Yahoo Finance.")
    return history.dropna(subset=["Close"]).copy()


def build_us_fundamental_screen(sec_payload: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for company in sec_payload.get("companies", []):
        asset = _COMPANY_BY_SYMBOL.get(company.get("symbol"))
        if not asset:
            continue
        history = company.get("annual_history") or {}
        revenue = {str(row.get("period_end")): row.get("value") for row in history.get("revenue", [])}
        income = {str(row.get("period_end")): row.get("value") for row in history.get("net_income", [])}
        periods = sorted(set(revenue) & set(income))[-4:]
        records = [{"period_end": end, "revenue": float(revenue[end]), "net_income": float(income[end])} for end in periods]
        latest, prior = records[-1:] or [{}], records[-2:-1] or [{}]
        current, previous = latest[0], prior[0]
        margin = current.get("net_income", 0) / current["revenue"] * 100 if current.get("revenue", 0) > 0 else None
        revenue_growth = (current["revenue"] / previous["revenue"] - 1) * 100 if previous.get("revenue", 0) > 0 else None
        income_growth = (current["net_income"] / previous["net_income"] - 1) * 100 if previous.get("net_income", 0) > 0 else None
        rows.append({
            **asset,
            "periods": len(records),
            "latest_period": current.get("period_end"),
            "revenue": current.get("revenue"),
            "net_income": current.get("net_income"),
            "net_margin": margin,
            "revenue_growth_yoy": revenue_growth,
            "income_growth_yoy": income_growth,
            "positive_profit_years": sum(record["net_income"] > 0 for record in records),
            "classification": "Histórico curto" if len(records) < 2 else "Aguardando comparação",
        })

    for row in rows:
        peers = [peer for peer in rows if peer["sector"] == row["sector"] and peer["periods"] >= 2]
        pool = peers if len(peers) >= 3 else [peer for peer in rows if peer["periods"] >= 2]
        dimensions = []
        for key, higher_is_better in (("net_margin", True), ("income_growth_yoy", True), ("revenue_growth_yoy", True)):
            value = row.get(key)
            values = [peer[key] for peer in pool if peer.get(key) is not None]
            score = _percentile(float(value), [float(item) for item in values]) if value is not None else None
            dimensions.append(score if higher_is_better or score is None else 100 - score)
        available = [value for value in dimensions if value is not None]
        row["score"] = sum(available) / len(available) if len(available) >= 2 else None
        if row["periods"] < 2 or len(available) < 2:
            row["classification"] = "Dados insuficientes"
        elif row.get("net_income") is not None and row["net_income"] <= 0:
            row["classification"] = "Lucro negativo"
        elif row["score"] >= 70:
            row["classification"] = "Fundamentos fortes no universo"
        elif row["score"] < 35:
            row["classification"] = "Atenção fundamental"
        else:
            row["classification"] = "Fundamentos mistos"
        row["comparison_basis"] = "Setor" if len(peers) >= 3 else "Universo coberto"
    rows.sort(key=lambda row: row.get("score") if row.get("score") is not None else -1, reverse=True)
    return {
        "rows": rows,
        "coverage": {"available": sum(row["periods"] > 0 for row in rows), "universe": len(ASSET_UNIVERSE), "scored": sum(row.get("score") is not None for row in rows)},
        "updated_at": sec_payload.get("captured_at"),
        "errors": sec_payload.get("errors") or [],
        "source": "SEC EDGAR · demonstrações anuais 10-K",
    }


def build_us_fundamental_quality_screen(sec_payload: dict[str, Any]) -> dict[str, Any]:
    observations = []
    metrics = (
        "revenue", "net_income", "operating_cash_flow", "capex", "assets", "equity",
        "cash", "current_debt", "long_term_debt",
    )
    for company in sec_payload.get("companies", []):
        asset = _COMPANY_BY_SYMBOL.get(company.get("symbol"))
        if not asset:
            continue
        annual = company.get("annual_history") or {}
        by_period: dict[str, dict[str, Any]] = {}
        for metric in metrics:
            for item in annual.get(metric) or []:
                period_end = str(item.get("period_end") or "")[:10]
                value = item.get("value")
                if period_end and value is not None:
                    by_period.setdefault(period_end, {"period_end": period_end})[metric] = value
        history = list(by_period.values())
        for record in history:
            if record.get("current_debt") is not None or record.get("long_term_debt") is not None:
                record["debt"] = float(record.get("current_debt") or 0) + float(record.get("long_term_debt") or 0)
            if record.get("debt") is not None and record.get("cash") is not None:
                record["net_debt"] = record["debt"] - float(record["cash"])
        observations.append({"asset": asset, "source": "SEC EDGAR · CompanyFacts", "history": history})
    result = build_fundamental_quality_screen(observations)
    result["updated_at"] = sec_payload.get("captured_at")
    result["source"] = "SEC EDGAR · demonstrações anuais 10-K/10-Q"
    result["errors"] = sec_payload.get("errors") or []
    return result


def build_us_graham_screen(sec_payload: dict[str, Any], price_rows: list[dict[str, Any]]) -> dict[str, Any]:
    prices = {row["symbol"]: row.get("price") for row in price_rows}
    output = []
    for company in sec_payload.get("companies", []):
        asset = _COMPANY_BY_SYMBOL.get(company.get("symbol"))
        if not asset:
            continue
        metrics = company.get("annual_facts") or {}
        eps = (metrics.get("eps") or {}).get("value")
        equity = (metrics.get("equity") or {}).get("value")
        shares = (metrics.get("shares") or {}).get("value")
        bvps = equity / shares if equity is not None and shares is not None and shares > 0 else None
        output.append({
            **asset,
            "eps": eps,
            "bvps": bvps,
            "price": prices.get(company["symbol"]),
            "period_end": (metrics.get("eps") or {}).get("period_end") or (metrics.get("equity") or {}).get("period_end"),
            "source": "SEC EDGAR · LPA/VPA anual; Yahoo Finance · fechamento diário",
        })
    rows = []
    for item in output:
        eps, bvps, price = item["eps"], item["bvps"], item["price"]
        graham = math.sqrt(22.5 * eps * bvps) if eps and bvps and eps > 0 and bvps > 0 else None
        rows.append({
            **item,
            "graham_price": graham,
            "margin_pct": (1 - price / graham) * 100 if price and graham and price > 0 else None,
            "pe": price / eps if price and eps and price > 0 and eps > 0 else None,
            "pb": price / bvps if price and bvps and price > 0 and bvps > 0 else None,
            "status": "LPA/VPA indisponível" if eps is None or bvps is None else "LPA/VPA não positivos" if eps <= 0 or bvps <= 0 else "Preço indisponível" if price is None else "Abaixo da referência Graham" if graham and price < graham else "Acima da referência Graham",
        })
    rows.sort(key=lambda row: row.get("margin_pct") if row.get("margin_pct") is not None else -math.inf, reverse=True)
    return {"rows": rows, "coverage": sum(row["graham_price"] is not None for row in rows), "universe": len(rows), "formula": "√(22,5 × LPA × VPA) · referência simplificada, não valuation completo"}


def build_us_dcf_screen(sec_payload: dict[str, Any], price_rows: list[dict[str, Any]], *, wacc_pct: float = 9.0, fcf_growth_pct: float = 5.0, terminal_growth_pct: float = 2.5) -> dict[str, Any]:
    if wacc_pct <= terminal_growth_pct or wacc_pct <= 0:
        raise ValueError("WACC precisa ser maior que o crescimento terminal e que zero.")
    prices = {row["symbol"]: row.get("price") for row in price_rows}
    results = []
    for company in sec_payload.get("companies", []):
        asset = _COMPANY_BY_SYMBOL.get(company.get("symbol"))
        if not asset:
            continue
        history = company.get("annual_history") or {}
        by_metric = {
            key: {str(item.get("period_end")): item.get("value") for item in history.get(key, [])}
            for key in ("operating_cash_flow", "capex", "cash", "current_debt", "long_term_debt", "shares")
        }
        common_dates = set.intersection(*(set(values) for values in by_metric.values())) if by_metric and all(by_metric.values()) else set()
        period = max(common_dates) if common_dates else None
        values = {key: by_metric[key].get(period) if period else None for key in by_metric}
        fcf = None
        if values["operating_cash_flow"] is not None and values["capex"] is not None:
            fcf = float(values["operating_cash_flow"]) - abs(float(values["capex"]))
        per_share = None
        price = prices.get(company["symbol"])
        financial_institution = asset["sector"] == "Financeiro"
        if not financial_institution and fcf is not None and fcf > 0 and values["shares"] is not None and float(values["shares"]) > 0 and all(values[key] is not None for key in ("cash", "current_debt", "long_term_debt")):
            wacc, growth, terminal = wacc_pct / 100, fcf_growth_pct / 100, terminal_growth_pct / 100
            forecast = [fcf * (1 + growth) ** year for year in range(1, 6)]
            enterprise = sum(amount / (1 + wacc) ** year for year, amount in enumerate(forecast, start=1))
            terminal_value = forecast[-1] * (1 + terminal) / (wacc - terminal)
            enterprise += terminal_value / (1 + wacc) ** 5
            equity_value = enterprise + float(values["cash"]) - float(values["current_debt"]) - float(values["long_term_debt"])
            per_share = equity_value / float(values["shares"])
        results.append({
            **asset,
            "price": price,
            "fcf": fcf,
            "period_end": period,
            "dcf_price": per_share,
            "upside_pct": (per_share / price - 1) * 100 if per_share is not None and price and price > 0 else None,
            "status": "DCF tradicional não aplicado a instituições financeiras" if financial_institution else "Cenário calculável" if per_share is not None else "Dados insuficientes ou FCF não positivo",
        })
    return {
        "rows": results,
        "coverage": sum(row["dcf_price"] is not None for row in results),
        "universe": len(results),
        "assumptions": {"wacc_pct": wacc_pct, "fcf_growth_pct": fcf_growth_pct, "terminal_growth_pct": terminal_growth_pct, "projection_years": 5},
        "updated_at": sec_payload.get("captured_at"),
    }


def fetch_terminal_us_fundamentals(user_agent: str) -> dict[str, Any]:
    return fetch_sec_company_data(
        user_agent,
        company_universe=SEC_TERMINAL_US_COMPANIES,
        include_filings=False,
        delay_seconds=0.12,
    )
