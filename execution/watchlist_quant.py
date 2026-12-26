"""Deterministic quant screening for the WATCHLIST QUANT page.

The module reuses the dashboard/watchlist universe and builds simple,
explainable quant screens: momentum, mean reversion and pairs/stat-arb.
"""

from __future__ import annotations

import math
import time
from datetime import datetime
from typing import Any

import pandas as pd
import yfinance as yf
import numpy as np
from statsmodels.stats.multitest import multipletests
from statsmodels.tsa.stattools import coint

from execution.watchlist_ai import ASSET_GROUPS


RETURN_ANOMALY_ASSETS = [
    {"ticker": "^GSPC", "symbol": "S&P 500", "aliases": ["SPX", "SP500"], "block": "Índices"},
    {"ticker": "^IXIC", "symbol": "Nasdaq 100", "aliases": ["NASDAQ", "NASDAQ100", "NDX"], "block": "Índices"},
]


def _safe_float(value, default=0.0) -> float:
    try:
        value = float(value)
        if math.isfinite(value):
            return value
    except Exception:
        pass
    return default


def _asset_universe(limit_per_block: int = 12) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for block, group in ASSET_GROUPS.items():
        for symbol, meta in list(group.get("assets", {}).items())[:limit_per_block]:
            rows.append({
                "symbol": symbol,
                "ticker": meta["ticker"],
                "aliases": meta.get("aliases", []),
                "block": block,
                "sector": meta.get("sector", block),
                "driver": meta.get("driver", ""),
            })
    return rows


def _download_history(tickers: list[str], period: str = "1y") -> dict[str, pd.DataFrame]:
    frames: dict[str, pd.DataFrame] = {}
    unique = sorted(set(tickers))
    for start in range(0, len(unique), 8):
        chunk = unique[start:start + 8]
        data = pd.DataFrame()
        for attempt in range(2):
            try:
                data = yf.download(
                    chunk,
                    period=period,
                    interval="1d",
                    group_by="ticker",
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                    timeout=18,
                )
                if data is not None and not data.empty:
                    break
            except Exception:
                time.sleep(0.8 + attempt)
        if data is None or data.empty:
            continue
        for ticker in chunk:
            try:
                if isinstance(data.columns, pd.MultiIndex):
                    if ticker not in set(data.columns.get_level_values(0)):
                        continue
                    df = data[ticker].dropna(subset=["Close"]).copy()
                else:
                    df = data.dropna(subset=["Close"]).copy()
                if not df.empty:
                    frames[ticker] = df
            except Exception:
                continue
        time.sleep(0.25)
    return frames


def _ret(close: pd.Series, periods: int) -> float:
    if len(close) <= periods:
        return 0.0
    prev = _safe_float(close.iloc[-periods - 1], 0.0)
    last = _safe_float(close.iloc[-1], 0.0)
    return ((last / prev) - 1) * 100 if prev > 0 else 0.0


def _atr(df: pd.DataFrame, length: int = 14) -> float:
    if len(df) < length + 1:
        return 0.0
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    return _safe_float(tr.rolling(length).mean().iloc[-1], 0.0)


def _snapshot(
    asset: dict[str, str],
    df: pd.DataFrame,
    realtime_quote: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if df.empty or len(df) < 80:
        return None
    close = df["Close"].astype(float)
    historical_price = _safe_float(close.iloc[-1])
    price = _safe_float((realtime_quote or {}).get("price"), historical_price)
    ma20 = _safe_float(close.rolling(20).mean().iloc[-1])
    ma50 = _safe_float(close.rolling(50).mean().iloc[-1])
    ma200 = _safe_float(close.rolling(200).mean().iloc[-1], ma50)
    def current_return(periods: int) -> float:
        if len(close) <= periods:
            return 0.0
        reference = _safe_float(close.iloc[-periods - 1], 0.0)
        return ((price / reference) - 1) * 100 if reference > 0 else 0.0

    ret20 = current_return(20)
    ret60 = current_return(60)
    ret120 = current_return(120)
    vol20 = _safe_float(close.pct_change().tail(20).std() * math.sqrt(252) * 100, 0.0)
    vol60 = _safe_float(close.pct_change().tail(60).std() * math.sqrt(252) * 100, vol20)
    vol252 = _safe_float(close.pct_change().tail(252).std() * math.sqrt(252) * 100, vol60)
    atr14 = _atr(df)
    z20 = 0.0
    std20 = _safe_float(close.tail(20).std(), 0.0)
    if std20 > 0:
        z20 = (price - ma20) / std20
    sigma252 = 0.0
    std252 = _safe_float(close.tail(252).std(), 0.0)
    mean252 = _safe_float(close.tail(252).mean(), ma200)
    if std252 > 0:
        sigma252 = (price - mean252) / std252
    atr_pct = (atr14 / price) * 100 if price > 0 else 0.0
    vol_ratio = vol20 / vol252 if vol252 > 0 else 1.0
    price_std20 = _safe_float(close.tail(20).std(), 0.0)
    if price_std20 > 0:
        z20 = (price - ma20) / price_std20
    if std252 > 0:
        sigma252 = (price - mean252) / std252
    return {
        **asset,
        "price": price,
        "price_source": str((realtime_quote or {}).get("source") or "Yahoo Finance diário"),
        "market_type": (realtime_quote or {}).get("market_type"),
        "is_realtime": bool(realtime_quote),
        "quote_age_seconds": (realtime_quote or {}).get("age_seconds"),
        "ma20": ma20,
        "ma50": ma50,
        "ma200": ma200,
        "ret20": ret20,
        "ret60": ret60,
        "ret120": ret120,
        "vol20": vol20,
        "vol60": vol60,
        "vol252": vol252,
        "vol_ratio": vol_ratio,
        "atr14": atr14,
        "atr_pct": atr_pct,
        "z20": z20,
        "sigma252": sigma252,
        "support": _safe_float(df["Low"].astype(float).tail(20).min(), price),
        "resistance": _safe_float(df["High"].astype(float).tail(20).max(), price),
    }


def _momentum_signal(s: dict[str, Any]) -> dict[str, Any]:
    up = s["price"] > s["ma50"] and s["ma20"] >= s["ma50"]
    down = s["price"] < s["ma50"] and s["ma20"] <= s["ma50"]
    raw = 50 + s["ret20"] * 1.2 + s["ret60"] * 0.65 + (8 if up else -8 if down else 0)
    score = max(0, min(100, raw - max(0, s["vol20"] - 45) * 0.18))
    direction = "compra" if score >= 55 else "venda"
    if direction == "venda":
        entry = max(s["price"], s["ma20"])
        stop = max(s["resistance"], entry + s["atr14"] * 2.0)
        target = entry - s["atr14"] * 3.0
    else:
        entry = min(s["price"], s["ma20"])
        stop = min(s["support"], entry - s["atr14"] * 2.0)
        target = entry + s["atr14"] * 3.0
    return {
        **s,
        "strategy": "Momentum",
        "direction": direction,
        "score": round(score, 1),
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "setup": "tendencia persistente" if direction == "compra" else "tendencia baixista persistente",
    }


def _mean_reversion_signal(s: dict[str, Any]) -> dict[str, Any] | None:
    if abs(s["z20"]) < 1.35:
        return None
    direction = "venda" if s["z20"] > 1.35 else "compra"
    score = min(100, 55 + abs(s["z20"]) * 14 + max(0, 35 - s["vol20"]) * 0.25)
    entry = s["price"]
    if direction == "venda":
        stop = entry + max(s["atr14"] * 1.6, abs(entry - s["ma20"]) * 0.65)
        target = s["ma20"]
    else:
        stop = entry - max(s["atr14"] * 1.6, abs(entry - s["ma20"]) * 0.65)
        target = s["ma20"]
    return {
        **s,
        "strategy": "Mean Reversion",
        "direction": direction,
        "score": round(score, 1),
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "setup": f"z-score 20d {s['z20']:.2f}; retorno esperado ate media 20",
    }


def _event_driven_signal(s: dict[str, Any]) -> dict[str, Any] | None:
    impulse = abs(s["ret20"])
    if impulse < 4.0 and abs(s["z20"]) < 1.1:
        return None
    direction = "compra" if s["ret20"] > 0 and s["price"] >= s["ma20"] else "venda"
    score = min(100, 48 + impulse * 2.1 + abs(s["z20"]) * 8 + min(s["vol20"], 80) * 0.12)
    entry = s["price"]
    risk = max(s["atr14"] * 1.8, entry * 0.025)
    if direction == "venda":
        stop = entry + risk
        target = entry - risk * 1.8
    else:
        stop = entry - risk
        target = entry + risk * 1.8
    return {
        **s,
        "strategy": "Event-driven",
        "direction": direction,
        "score": round(score, 1),
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "setup": f"impulso 20d {s['ret20']:.2f}% com z-score {s['z20']:.2f}; monitorar continuidade pos-catalisador",
    }


def _volatility_signal(s: dict[str, Any]) -> dict[str, Any] | None:
    if s["vol20"] <= 0 or s["atr14"] <= 0:
        return None
    compression = (s["vol_ratio"] < 0.78 or s["vol20"] < 24) and abs(s["z20"]) < 1.0
    expansion = (s["vol_ratio"] > 1.18 or s["vol20"] >= 38) and abs(s["z20"]) >= 1.0
    stretched = abs(s.get("sigma252", 0.0)) >= 1.35 or abs(s["z20"]) >= 1.65
    if not compression and not expansion:
        return None
    if compression:
        direction = "compressao / breakout"
        regime = "Compressao"
    elif s["z20"] < 0:
        direction = "reversao compra"
        regime = "Expansao inferior"
    else:
        direction = "reversao venda"
        regime = "Expansao superior"
    score = 58 + max(0, 1 - s["vol_ratio"]) * 34 if compression else 54 + min(s["vol20"], 90) * 0.34 + abs(s["z20"]) * 6 + (8 if stretched else 0)
    entry = s["price"]
    stop = entry + s["atr14"] * 1.5 if direction == "reversao venda" else entry - s["atr14"] * 1.5
    target = entry - s["atr14"] * 2.4 if direction == "reversao venda" else entry + s["atr14"] * 2.4
    return {
        **s,
        "strategy": "Volatility",
        "direction": direction,
        "regime": regime,
        "score": round(max(0, min(100, score)), 1),
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "risk_unit": round(s["atr14"], 4),
        "expected_1atr": round(s["atr14"] / entry * 100, 2) if entry else 0.0,
        "setup": (
            f"vol20 {s['vol20']:.1f}% vs vol252 {s['vol252']:.1f}% ({s['vol_ratio']:.2f}x); "
            f"z20 {s['z20']:.2f}; sigma252 {s.get('sigma252', 0.0):.2f}; "
            f"risco base 1 ATR {s['atr_pct']:.2f}%"
        ),
    }


def _crypto_quant_signal(s: dict[str, Any]) -> dict[str, Any] | None:
    block = str(s.get("block", "")).lower()
    sector = str(s.get("sector", "")).lower()
    ticker = str(s.get("ticker", "")).upper()
    if not any(token in f"{block} {sector} {ticker}" for token in ["cripto", "crypto", "btc", "eth", "sol", "usdt"]):
        return None
    trend_bias = s["ret20"] * 1.4 + s["ret60"] * 0.7
    direction = "compra" if trend_bias >= 0 else "venda"
    score = min(100, 52 + abs(trend_bias) * 0.9 + abs(s["z20"]) * 6 + min(s["vol20"], 120) * 0.08)
    entry = s["price"]
    risk = max(s["atr14"] * 2.1, entry * 0.035)
    if direction == "venda":
        stop = entry + risk
        target = entry - risk * 2.0
    else:
        stop = entry - risk
        target = entry + risk * 2.0
    return {
        **s,
        "strategy": "Crypto Quant",
        "direction": direction,
        "score": round(score, 1),
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "setup": f"cripto beta; ret20 {s['ret20']:.2f}% ret60 {s['ret60']:.2f}% vol20 {s['vol20']:.2f}%",
    }


def _pairs_signals(
    universe: list[dict[str, str]],
    frames: dict[str, pd.DataFrame],
    max_pairs: int = 12,
    live_prices: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    by_ticker = {item["ticker"]: item for item in universe}
    tickers = [ticker for ticker in frames if ticker in by_ticker]
    closes = {}
    for ticker in tickers:
        close = frames[ticker]["Close"].astype(float).tail(160)
        if len(close) >= 80:
            closes[ticker] = close
    for i, a in enumerate(list(closes.keys())):
        for b in list(closes.keys())[i + 1:]:
            if by_ticker.get(a, {}).get("block") != by_ticker.get(b, {}).get("block"):
                continue
            joined = pd.concat([closes[a], closes[b]], axis=1).dropna()
            if len(joined) < 80:
                continue
            joined.columns = ["a", "b"]
            corr = _safe_float(joined["a"].pct_change().corr(joined["b"].pct_change()), 0.0)
            if corr < 0.72:
                continue
            ratio = joined["a"] / joined["b"]
            mean = _safe_float(ratio.tail(80).mean(), 0.0)
            std = _safe_float(ratio.tail(80).std(), 0.0)
            if std <= 0:
                continue
            live_a = _safe_float((live_prices or {}).get(a, {}).get("price"), 0.0)
            live_b = _safe_float((live_prices or {}).get(b, {}).get("price"), 0.0)
            price_mode = "WebSocket" if live_a > 0 and live_b > 0 else "Yahoo diário"
            current_ratio = live_a / live_b if live_a > 0 and live_b > 0 else _safe_float(ratio.iloc[-1], 0.0)
            z = _safe_float((current_ratio - mean) / std, 0.0)
            if abs(z) < 1.45:
                continue
            long_ticker, short_ticker = (b, a) if z > 0 else (a, b)
            score = min(100, 50 + corr * 25 + abs(z) * 12)
            signals.append({
                "strategy": "Pairs/StatArb",
                "pair": f"{by_ticker[a]['symbol']} / {by_ticker[b]['symbol']}",
                "block": by_ticker[a]["block"],
                "long": by_ticker[long_ticker]["symbol"],
                "short": by_ticker[short_ticker]["symbol"],
                "corr": round(corr, 2),
                "zscore": round(z, 2),
                "price_mode": price_mode,
                "score": round(score, 1),
                "setup": "spread acima da media" if z > 0 else "spread abaixo da media",
            })
    return sorted(signals, key=lambda row: row["score"], reverse=True)[:max_pairs]


def _cointegration_signals(
    universe: list[dict[str, str]],
    frames: dict[str, pd.DataFrame],
    max_pairs: int = 12,
    min_observations: int = 120,
    fdr_limit: float = 0.10,
    entry_zscore: float = 1.5,
    live_prices: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Engle-Granger pairs screened on log prices with BH-adjusted p-values."""
    by_ticker = {item["ticker"]: item for item in universe}
    closes: dict[str, pd.Series] = {}
    for ticker, frame in frames.items():
        column = "Close" if "Close" in frame.columns else "Adj Close"
        if column not in frame.columns:
            continue
        close = pd.to_numeric(frame[column], errors="coerce").dropna().tail(252)
        close = close[close > 0]
        if len(close) >= min_observations:
            closes[ticker] = close

    candidates: list[dict[str, Any]] = []
    tickers = list(closes)
    for index, ticker_a in enumerate(tickers):
        asset_a = by_ticker.get(ticker_a)
        if not asset_a:
            continue
        for ticker_b in tickers[index + 1:]:
            asset_b = by_ticker.get(ticker_b)
            if not asset_b or asset_a.get("block") != asset_b.get("block"):
                continue
            joined = pd.concat([closes[ticker_a], closes[ticker_b]], axis=1, join="inner").dropna()
            if len(joined) < min_observations:
                continue
            log_a = np.log(joined.iloc[:, 0].to_numpy(dtype=float))
            log_b = np.log(joined.iloc[:, 1].to_numpy(dtype=float))
            if np.std(log_a) <= 1e-12 or np.std(log_b) <= 1e-12:
                continue
            try:
                _test_stat, p_value, _critical_values = coint(log_a, log_b, trend="c", autolag="aic")
                hedge_ratio, intercept = np.polyfit(log_b, log_a, 1)
            except (ValueError, FloatingPointError, np.linalg.LinAlgError):
                continue
            if not math.isfinite(float(p_value)) or not math.isfinite(float(hedge_ratio)):
                continue

            spread = log_a - (intercept + hedge_ratio * log_b)
            recent_spread = spread[-80:]
            spread_std = float(np.std(recent_spread, ddof=1)) if len(recent_spread) > 1 else 0.0
            if spread_std <= 1e-12:
                continue
            live_a = _safe_float((live_prices or {}).get(ticker_a, {}).get("price"), 0.0)
            live_b = _safe_float((live_prices or {}).get(ticker_b, {}).get("price"), 0.0)
            if live_a > 0 and live_b > 0:
                current_spread = math.log(live_a) - (intercept + hedge_ratio * math.log(live_b))
                price_mode = "WebSocket"
            else:
                current_spread = float(spread[-1])
                price_mode = "Yahoo diário"
            zscore = float((current_spread - np.mean(recent_spread)) / spread_std)
            lagged = spread[:-1]
            delta = np.diff(spread)
            lag_var = float(np.var(lagged)) if len(lagged) else 0.0
            slope = float(np.cov(lagged, delta, ddof=0)[0, 1] / lag_var) if lag_var > 1e-12 else 0.0
            half_life = float(-math.log(2) / slope) if slope < 0 else None
            candidates.append({
                "pair": f"{asset_a['symbol']} / {asset_b['symbol']}",
                "block": asset_a["block"],
                "ticker_a": ticker_a,
                "ticker_b": ticker_b,
                "symbol_a": asset_a["symbol"],
                "symbol_b": asset_b["symbol"],
                "hedge_ratio": float(hedge_ratio),
                "p_value": float(p_value),
                "zscore": zscore,
                "price_mode": price_mode,
                "half_life": half_life,
                "observations": len(joined),
            })

    if not candidates:
        return []
    q_values = multipletests([row["p_value"] for row in candidates], method="fdr_bh")[1]
    signals = []
    for row, q_value in zip(candidates, q_values):
        q_value = float(q_value)
        if q_value > fdr_limit:
            continue
        zscore = row["zscore"]
        if abs(zscore) >= entry_zscore:
            direction = "SHORT spread" if zscore > 0 else "LONG spread"
            long_ticker, short_ticker = (row["ticker_b"], row["ticker_a"]) if zscore > 0 else (row["ticker_a"], row["ticker_b"])
            setup = "spread acima da faixa" if zscore > 0 else "spread abaixo da faixa"
        else:
            direction = "Neutro"
            long_ticker = short_ticker = None
            setup = "cointegrado; aguardando desvio do spread"
        score = min(100.0, 65.0 * (1.0 - q_value) + min(35.0, abs(zscore) * 10.0))
        signals.append({
            "strategy": "Cointegração Engle-Granger",
            "pair": row["pair"],
            "block": row["block"],
            "direction": direction,
            "long": by_ticker[long_ticker]["symbol"] if long_ticker else "—",
            "short": by_ticker[short_ticker]["symbol"] if short_ticker else "—",
            "hedge_ratio": round(row["hedge_ratio"], 3),
            "p_value": round(row["p_value"], 4),
            "q_value": round(q_value, 4),
            "zscore": round(zscore, 2),
            "price_mode": row["price_mode"],
            "half_life": round(row["half_life"], 1) if row["half_life"] is not None else None,
            "observations": row["observations"],
            "score": round(score, 1),
            "setup": setup,
        })
    return sorted(signals, key=lambda row: (row["q_value"], -abs(row["zscore"])))[:max_pairs]


def _fresh_realtime_prices(
    global_data: dict | None,
    universe: list[dict[str, str]],
    max_age_seconds: float = 20.0,
) -> dict[str, dict[str, Any]]:
    if not isinstance(global_data, dict):
        return {}
    categories = global_data.get("categories", global_data)
    if not isinstance(categories, dict):
        return {}

    normalized_universe: dict[str, dict[str, str]] = {}
    for asset in universe:
        aliases = [asset.get("symbol"), asset.get("ticker"), asset.get("name"), *asset.get("aliases", [])]
        for alias in aliases:
            key = str(alias or "").strip().upper().replace(" ", "")
            if key:
                normalized_universe[key] = asset

    live_prices: dict[str, dict[str, Any]] = {}
    for rows in categories.values():
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict) or not item.get("is_realtime"):
                continue
            try:
                age = float(item.get("age_seconds"))
                price = float(item.get("price"))
            except (TypeError, ValueError):
                continue
            if age < 0 or age > max_age_seconds or price <= 0:
                continue
            identifiers = {
                str(item.get(field) or "").strip().upper().replace(" ", "")
                for field in ("symbol", "source_symbol", "name", "display_symbol", "ticker")
            }
            identifiers.discard("")
            matched_assets = {normalized_universe[key]["ticker"] for key in identifiers if key in normalized_universe}
            for ticker in matched_assets:
                live_prices[ticker] = {
                    "price": price,
                    "source": str(item.get("source") or "WebSocket"),
                    "age_seconds": age,
                    "market_type": item.get("market_type"),
                    "source_symbol": item.get("source_symbol") or item.get("symbol"),
                }
    return live_prices


def _return_anomaly_signal(
    frames: dict[str, pd.DataFrame],
    live_prices: dict[str, dict[str, Any]] | None = None,
    window: int = 60,
    threshold: float = 1.5,
) -> dict[str, Any]:
    spx = frames.get("^GSPC", pd.DataFrame())
    nasdaq = frames.get("^IXIC", pd.DataFrame())
    if spx.empty or nasdaq.empty or "Close" not in spx or "Close" not in nasdaq:
        return {"ready": False, "reason": "Histórico diário do S&P 500 ou Nasdaq indisponível."}

    prices = pd.concat([
        pd.to_numeric(spx["Close"], errors="coerce").rename("spx"),
        pd.to_numeric(nasdaq["Close"], errors="coerce").rename("nasdaq"),
    ], axis=1).dropna()
    prices = prices[(prices["spx"] > 0) & (prices["nasdaq"] > 0)]
    returns = prices.pct_change().dropna() * 100
    if len(returns) < window + 5:
        return {"ready": False, "reason": f"Histórico insuficiente: necessários ao menos {window + 5} pregões alinhados."}

    sample = returns.tail(window)
    variance_nasdaq = float(sample["nasdaq"].var(ddof=1))
    if not math.isfinite(variance_nasdaq) or variance_nasdaq <= 1e-12:
        return {"ready": False, "reason": "Variação insuficiente no Nasdaq para estimar a relação do par."}
    beta = float(sample["spx"].cov(sample["nasdaq"]) / variance_nasdaq)
    residual_history = sample["spx"] - beta * sample["nasdaq"]
    mean = float(residual_history.mean())
    std = float(residual_history.std(ddof=1))
    if not math.isfinite(std) or std <= 1e-9:
        return {"ready": False, "reason": "Dispersão histórica insuficiente para calcular a anomalia."}

    latest_daily = returns.iloc[-1]
    live_spx = _safe_float((live_prices or {}).get("^GSPC", {}).get("price"), 0.0)
    live_nasdaq = _safe_float((live_prices or {}).get("^IXIC", {}).get("price"), 0.0)
    live_pair = live_spx > 0 and live_nasdaq > 0
    if live_pair:
        spx_close = prices["spx"]
        nasdaq_close = prices["nasdaq"]
        try:
            from zoneinfo import ZoneInfo

            today_ny = datetime.now(ZoneInfo("America/New_York")).date()
            last_date = pd.Timestamp(prices.index[-1]).date()
        except Exception:
            today_ny = datetime.now().date()
            last_date = pd.Timestamp(prices.index[-1]).date()
        ref_index = -2 if last_date >= today_ny and len(prices) > 1 else -1
        spx_ref = _safe_float(spx_close.iloc[ref_index], 0.0)
        nasdaq_ref = _safe_float(nasdaq_close.iloc[ref_index], 0.0)
        spx_return = (live_spx / spx_ref - 1) * 100 if spx_ref > 0 else float(latest_daily["spx"])
        nasdaq_return = (live_nasdaq / nasdaq_ref - 1) * 100 if nasdaq_ref > 0 else float(latest_daily["nasdaq"])
        price_mode = "WebSocket · proxy perpétuo"
    else:
        spx_return = float(latest_daily["spx"])
        nasdaq_return = float(latest_daily["nasdaq"])
        price_mode = "Yahoo · último candle diário"

    residual_now = spx_return - beta * nasdaq_return
    zscore = (residual_now - mean) / std
    if zscore >= threshold:
        state = "S&P 500 relativamente esticado"
        convergence = "Se o spread reverter, Nasdaq pode recuperar terreno relativo"
        long_side, short_side = "Nasdaq 100", "S&P 500"
        anomaly_asset = "S&P 500"
        relative_reading = "O retorno do S&P 500 está acima da relação beta-ajustada com o Nasdaq."
        action_guidance = "Manter o par em observação; considerar a hipótese apenas se o Z parar de subir e começar a recuar em direção a zero."
    elif zscore <= -threshold:
        state = "S&P 500 relativamente pressionado"
        convergence = "Se o spread reverter, S&P 500 pode recuperar terreno relativo"
        long_side, short_side = "S&P 500", "Nasdaq 100"
        anomaly_asset = "Nasdaq 100"
        relative_reading = "O S&P 500 está abaixo da relação beta-ajustada com o Nasdaq."
        action_guidance = "Manter o par em observação; considerar a hipótese apenas se o Z parar de cair e começar a subir em direção a zero."
    else:
        state = "Sem distorção relevante"
        convergence = "Spread dentro da faixa histórica de referência"
        long_side = short_side = "—"
        anomaly_asset = "Nenhum"
        relative_reading = (
            "S&P 500 lidera levemente no spread ajustado." if zscore > 0 else
            "Nasdaq lidera levemente no spread ajustado." if zscore < 0 else
            "Os dois índices estão próximos da média do spread ajustado."
        )
        action_guidance = f"Sem par sugerido agora; aguardar o Z ultrapassar +{threshold:.1f} ou -{threshold:.1f} para investigar uma distorção."

    chart_returns = returns.copy()
    chart_residual = chart_returns["spx"] - beta * chart_returns["nasdaq"]
    chart_z = (chart_residual - mean) / std
    chart_points = [
        {"date": pd.Timestamp(index).strftime("%Y-%m-%d"), "zscore": round(float(value), 3)}
        for index, value in chart_z.tail(window).items()
        if math.isfinite(float(value))
    ]
    return {
        "ready": True,
        "pair": "S&P 500 / Nasdaq 100",
        "spx_return_pct": round(spx_return, 3),
        "nasdaq_return_pct": round(nasdaq_return, 3),
        "beta": round(beta, 3),
        "residual_pp": round(residual_now, 3),
        "historical_mean_pp": round(mean, 3),
        "zscore": round(zscore, 2),
        "threshold": threshold,
        "state": state,
        "convergence": convergence,
        "anomaly_asset": anomaly_asset,
        "relative_reading": relative_reading,
        "action_guidance": action_guidance,
        "long": long_side,
        "short": short_side,
        "price_mode": price_mode,
        "chart_points": chart_points,
        "observations": len(sample),
        "quote_sources": {
            "spx": (live_prices or {}).get("^GSPC", {}).get("source"),
            "nasdaq": (live_prices or {}).get("^IXIC", {}).get("source"),
        } if live_pair else {},
    }


def _benchmark_pair_trade(
    frames: dict[str, pd.DataFrame],
    live_prices: dict[str, dict[str, Any]] | None = None,
    min_observations: int = 120,
    max_observations: int = 252,
    spread_window: int = 80,
    coint_limit: float = 0.10,
    entry_zscore: float = 2.0,
    exit_zscore: float = 0.5,
    invalidation_zscore: float = 3.0,
) -> dict[str, Any]:
    """Screen a preselected S&P 500/Nasdaq log-price spread for paper trading."""
    spx = frames.get("^GSPC", pd.DataFrame())
    nasdaq = frames.get("^IXIC", pd.DataFrame())
    if spx.empty or nasdaq.empty or "Close" not in spx or "Close" not in nasdaq:
        return {"ready": False, "reason": "Histórico diário do S&P 500 ou Nasdaq indisponível."}

    prices = pd.concat([
        pd.to_numeric(spx["Close"], errors="coerce").rename("spx"),
        pd.to_numeric(nasdaq["Close"], errors="coerce").rename("nasdaq"),
    ], axis=1, join="inner").dropna().tail(max_observations)
    prices = prices[(prices["spx"] > 0) & (prices["nasdaq"] > 0)]
    try:
        from zoneinfo import ZoneInfo

        today_ny = datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        today_ny = datetime.now().date()
    if len(prices) > min_observations and pd.Timestamp(prices.index[-1]).date() >= today_ny:
        prices = prices.iloc[:-1]
    if len(prices) < min_observations:
        return {
            "ready": False,
            "reason": f"Histórico insuficiente: necessários ao menos {min_observations} pregões alinhados.",
        }

    log_spx = np.log(prices["spx"].to_numpy(dtype=float))
    log_nasdaq = np.log(prices["nasdaq"].to_numpy(dtype=float))
    if np.std(log_spx) <= 1e-12 or np.std(log_nasdaq) <= 1e-12:
        return {"ready": False, "reason": "Variação insuficiente para estimar o spread do par."}

    try:
        _test_stat, p_value, _critical_values = coint(log_spx, log_nasdaq, trend="c", autolag="aic")
        beta, intercept = np.polyfit(log_nasdaq, log_spx, 1)
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        return {"ready": False, "reason": "Não foi possível estimar a relação estatística do par."}
    if not math.isfinite(float(p_value)) or not math.isfinite(float(beta)) or beta <= 0:
        return {"ready": False, "reason": "Estimativa inválida ou hedge ratio não positivo para o par."}

    spread = log_spx - (intercept + beta * log_nasdaq)
    recent_spread = spread[-min(spread_window, len(spread)):]
    spread_mean = float(np.mean(recent_spread))
    spread_std = float(np.std(recent_spread, ddof=1)) if len(recent_spread) > 1 else 0.0
    if not math.isfinite(spread_std) or spread_std <= 1e-12:
        return {"ready": False, "reason": "Dispersão histórica insuficiente para calcular o Z-score do spread."}

    live_spx = _safe_float((live_prices or {}).get("^GSPC", {}).get("price"), 0.0)
    live_nasdaq = _safe_float((live_prices or {}).get("^IXIC", {}).get("price"), 0.0)
    live_pair = live_spx > 0 and live_nasdaq > 0
    if live_pair:
        # Anchor the proxy quotes to each instrument's own last close to avoid
        # treating an index/perpetual price-level basis as a spread signal.
        current_spread = float(spread[-1]) + math.log(live_spx / float(prices["spx"].iloc[-1])) \
            - beta * math.log(live_nasdaq / float(prices["nasdaq"].iloc[-1]))
        price_mode = "WebSocket · variação relativa desde o último fechamento"
    else:
        current_spread = float(spread[-1])
        price_mode = "Yahoo · último candle diário"
    zscore = float((current_spread - spread_mean) / spread_std)

    lagged = spread[:-1]
    changes = np.diff(spread)
    lag_var = float(np.var(lagged)) if len(lagged) else 0.0
    slope = float(np.cov(lagged, changes, ddof=0)[0, 1] / lag_var) if lag_var > 1e-12 else 0.0
    half_life = float(-math.log(2) / slope) if slope < 0 else None
    cointegrated = float(p_value) <= coint_limit
    long_side = short_side = "—"
    direction = "Aguardar"
    if not cointegrated:
        state = "Relação não validada"
        guidance = "O teste Engle–Granger não confirmou cointegração na janela; não há hipótese de par agora."
    elif abs(zscore) >= invalidation_zscore:
        state = "Extremo fora da faixa de entrada"
        guidance = "O spread ultrapassou a faixa candidata de invalidação; não perseguir a divergência. Reavaliar o modelo."
    elif zscore >= entry_zscore:
        state = "Spread esticado acima da média"
        direction = "SHORT spread"
        long_side, short_side = "Nasdaq 100", "S&P 500"
        guidance = "Hipótese de paper trade: short S&P 500 e long Nasdaq, com nocional ajustado pelo beta; observar reversão do spread."
    elif zscore <= -entry_zscore:
        state = "Spread esticado abaixo da média"
        direction = "LONG spread"
        long_side, short_side = "S&P 500", "Nasdaq 100"
        guidance = "Hipótese de paper trade: long S&P 500 e short Nasdaq, com nocional ajustado pelo beta; observar reversão do spread."
    elif abs(zscore) <= exit_zscore:
        state = "Próximo da média · zona candidata de saída"
        guidance = "Spread perto da média; pela regra candidata, seria zona para encerrar uma posição de reversão, não abrir outra."
    else:
        state = "Spread dentro da faixa de espera"
        guidance = f"Sem entrada: aguardar |Z| ≥ {entry_zscore:.1f}; a zona candidata de saída é |Z| ≤ {exit_zscore:.1f}."

    chart_points = [
        {"date": pd.Timestamp(index).strftime("%Y-%m-%d"), "zscore": round(float(value), 3)}
        for index, value in zip(prices.index[-len(recent_spread):], (recent_spread - spread_mean) / spread_std)
        if math.isfinite(float(value))
    ]
    chart_points.append({"date": "Atual", "zscore": round(zscore, 3)})
    quote_sources = {
        "spx": (live_prices or {}).get("^GSPC", {}).get("source"),
        "nasdaq": (live_prices or {}).get("^IXIC", {}).get("source"),
    } if live_pair else {}
    quote_ages = {
        "spx": (live_prices or {}).get("^GSPC", {}).get("age_seconds"),
        "nasdaq": (live_prices or {}).get("^IXIC", {}).get("age_seconds"),
    } if live_pair else {}
    return {
        "ready": True,
        "pair": "S&P 500 / Nasdaq 100",
        "model": "Spread de log-preços · OLS + Engle–Granger",
        "direction": direction,
        "state": state,
        "guidance": guidance,
        "long": long_side,
        "short": short_side,
        "beta": round(float(beta), 4),
        "p_value": round(float(p_value), 5),
        "cointegrated": cointegrated,
        "coint_limit": coint_limit,
        "zscore": round(zscore, 3),
        "entry_zscore": entry_zscore,
        "exit_zscore": exit_zscore,
        "invalidation_zscore": invalidation_zscore,
        "half_life_days": round(half_life, 1) if half_life is not None and math.isfinite(half_life) else None,
        "observations": len(prices),
        "price_mode": price_mode,
        "quote_sources": quote_sources,
        "quote_ages_seconds": quote_ages,
        "chart_points": chart_points,
        "spread_definition": "ln(S&P 500) − (α + β × ln(Nasdaq 100))",
    }


def build_watchlist_quant(
    global_data: dict | None = None,
    max_items: int = 12,
    history_frames: dict[str, pd.DataFrame] | None = None,
) -> dict[str, Any]:
    universe = _asset_universe()
    quant_assets = universe + RETURN_ANOMALY_ASSETS
    frames = history_frames if history_frames is not None else _download_history([item["ticker"] for item in quant_assets])
    live_prices = _fresh_realtime_prices(global_data, quant_assets)
    snapshots = []
    for item in universe:
        snap = _snapshot(item, frames.get(item["ticker"], pd.DataFrame()), live_prices.get(item["ticker"]))
        if snap:
            snapshots.append(snap)

    momentum = sorted((_momentum_signal(s) for s in snapshots), key=lambda row: row["score"], reverse=True)[:max_items]
    mean_reversion = sorted(
        [signal for signal in (_mean_reversion_signal(s) for s in snapshots) if signal],
        key=lambda row: row["score"],
        reverse=True,
    )[:max_items]
    pairs = _pairs_signals(universe, frames, max_pairs=max_items, live_prices=live_prices)
    cointegration = _cointegration_signals(universe, frames, max_pairs=max_items, live_prices=live_prices)
    return_anomaly = _return_anomaly_signal(frames, live_prices)
    benchmark_pair_trade = _benchmark_pair_trade(frames, live_prices)
    event_driven = sorted(
        [signal for signal in (_event_driven_signal(s) for s in snapshots) if signal],
        key=lambda row: row["score"],
        reverse=True,
    )[:max_items]
    volatility = sorted(
        [signal for signal in (_volatility_signal(s) for s in snapshots) if signal],
        key=lambda row: row["score"],
        reverse=True,
    )[:max_items]
    crypto_quant = sorted(
        [signal for signal in (_crypto_quant_signal(s) for s in snapshots) if signal],
        key=lambda row: row["score"],
        reverse=True,
    )[:max_items]
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "assets_loaded": len(snapshots),
        "realtime_assets": len(live_prices),
        "realtime_symbols": sorted(
            item["symbol"] for item in quant_assets if item["ticker"] in live_prices
        ),
        "momentum": momentum,
        "mean_reversion": mean_reversion,
        "pairs": pairs,
        "cointegration": cointegration,
        "benchmark_pair_trade": benchmark_pair_trade,
        "return_anomaly": return_anomaly,
        "event_driven": event_driven,
        "volatility": volatility,
        "crypto_quant": crypto_quant,
        "summary": {
            "top_momentum": momentum[0]["symbol"] if momentum else "---",
            "top_reversion": mean_reversion[0]["symbol"] if mean_reversion else "---",
            "top_pair": pairs[0]["pair"] if pairs else "---",
            "top_cointegration": cointegration[0]["pair"] if cointegration else "---",
            "top_event": event_driven[0]["symbol"] if event_driven else "---",
            "top_volatility": volatility[0]["symbol"] if volatility else "---",
            "top_crypto": crypto_quant[0]["symbol"] if crypto_quant else "---",
        },
    }
