"""Intraday, class-relative rotation metrics for the dashboard summary."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from statistics import median
from typing import Any


RADAR_ASSETS: tuple[dict[str, Any], ...] = (
    {"symbol": "^GSPC", "label": "S&P 500", "group": "Índices", "aliases": ("^GSPC", "S&P 500", "SPX")},
    {"symbol": "^IXIC", "label": "Nasdaq", "group": "Índices", "aliases": ("^IXIC", "NASDAQ", "NASDAQ 100")},
    {"symbol": "EWZ", "label": "EWZ", "group": "Índices", "aliases": ("EWZ", "EWZ (BRAZIL ETF)")},
    *(
        {"symbol": symbol, "label": label, "group": "Ações EUA", "aliases": (symbol, label)}
        for symbol, label in (
            ("AAPL", "Apple"), ("MSFT", "Microsoft"), ("GOOGL", "Alphabet"),
            ("AMZN", "Amazon"), ("META", "Meta"), ("NVDA", "NVIDIA"), ("TSLA", "Tesla"),
        )
    ),
    {"symbol": "FRED:DGS2", "label": "Treasury 2Y", "group": "Treasuries", "kind": "yield", "aliases": ("FRED:DGS2", "US02Y", "US 02Y (YIELD)")},
    {"symbol": "^TNX", "label": "Treasury 10Y", "group": "Treasuries", "kind": "yield", "aliases": ("^TNX", "US10Y", "US 10Y (YIELD)")},
    {"symbol": "^TYX", "label": "Treasury 30Y", "group": "Treasuries", "kind": "yield", "aliases": ("^TYX", "US30Y", "US 30Y (YIELD)")},
    {"symbol": "DX-Y.NYB", "label": "DXY", "group": "Moedas", "aliases": ("DX-Y.NYB", "DXY", "DXY (DÓLAR INDEX)")},
    {"symbol": "EURUSD=X", "label": "EUR/USD", "group": "Moedas", "aliases": ("EURUSD=X", "EURUSD", "EUR/USD")},
    {"symbol": "AUDJPY", "label": "AUD/JPY", "group": "Moedas", "aliases": ("AUDJPY", "AUD/JPY")},
    {"symbol": "BRL=X", "label": "USDT/BRL", "group": "Moedas", "aliases": ("BRL=X", "USDBRL", "USDTBRL", "USDT/BRL", "USD/BRL")},
    {"symbol": "GC=F", "label": "Ouro", "group": "Commodities", "aliases": ("GC=F", "GOLD", "OURO")},
    {"symbol": "BZ=F", "label": "Brent", "group": "Commodities", "aliases": ("BZ=F", "BRENT", "BRENT OIL")},
    {"symbol": "CL=F", "label": "WTI", "group": "Commodities", "aliases": ("CL=F", "WTI", "WTI OIL")},
    *(
        {"symbol": asset, "label": label, "group": "Cripto", "aliases": (asset,)}
        for asset, label in (
            ("BTC", "Bitcoin"), ("ETH", "Ethereum"), ("SOL", "Solana"), ("BNB", "BNB"),
            ("AAVE", "Aave"), ("LINK", "Chainlink"), ("ONDO", "Ondo"), ("NEAR", "NEAR"),
        )
    ),
)

CANDLE_HISTORY_SYMBOLS = {
    "S&P 500": "^GSPC",
    "Nasdaq 100": "^IXIC",
    "Ouro": "GC=F",
    "Petróleo Brent": "BZ=F",
    "DXY": "DX-Y.NYB",
    "Treasury 2Y": "FRED:DGS2",
    "Treasury 10Y": "^TNX",
    "Treasury 30Y": "^TYX",
}
NEUTRAL_BAND = 0.35


def _normal(value: Any) -> str:
    return "".join(char for char in str(value or "").upper() if char.isalnum())


def resolve_live_quotes(global_data: dict[str, Any], crypto_quotes: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    categories = global_data.get("categories", global_data) if isinstance(global_data, dict) else {}
    rows = [row for values in categories.values() if isinstance(values, list) for row in values if isinstance(row, dict)] if isinstance(categories, dict) else []
    exact: dict[str, dict[str, Any]] = {}
    for row in rows:
        for field in ("symbol", "ticker", "name", "display_symbol", "underlying", "source_symbol"):
            key = _normal(row.get(field))
            if key:
                exact.setdefault(key, row)

    resolved: dict[str, dict[str, Any]] = {}
    for spec in RADAR_ASSETS:
        if spec["group"] == "Cripto":
            quote = crypto_quotes.get(spec["symbol"], {})
        elif spec["symbol"] == "AUDJPY":
            quote = crypto_quotes.get("__AUDJPY__", {})
        else:
            quote = next((exact.get(_normal(alias)) for alias in spec["aliases"] if exact.get(_normal(alias))), {})
        if not isinstance(quote, dict) or not quote.get("is_realtime"):
            continue
        try:
            price = float(quote.get("price"))
            age = float(quote.get("age_seconds", 0))
        except (TypeError, ValueError, OverflowError):
            continue
        if price <= 0 or age > 90:
            continue
        resolved[spec["symbol"]] = {**spec, **quote, "price": price, "age_seconds": age}
    return resolved


def append_live_samples(
    history: dict[str, list[dict[str, float]]],
    quotes: dict[str, dict[str, Any]],
    *,
    now: float | None = None,
    min_interval_seconds: int = 30,
    max_points: int = 720,
) -> dict[str, list[dict[str, float]]]:
    now = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    updated = {symbol: list(points) for symbol, points in history.items()}
    for symbol, quote in quotes.items():
        try:
            price = float(quote["price"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if price <= 0:
            continue
        points = updated.setdefault(symbol, [])
        if points and now - points[-1]["ts"] < min_interval_seconds:
            continue
        points.append({"ts": now, "price": price})
        updated[symbol] = points[-max_points:]
    return updated


def merge_historical_samples(
    history: dict[str, list[dict[str, float]]],
    samples: dict[str, list[tuple[float, float]]],
    *,
    max_points: int = 1200,
) -> dict[str, list[dict[str, float]]]:
    """Merge cached candle closes into the session buffer without duplicating them."""
    updated = {symbol: list(points) for symbol, points in history.items()}
    for symbol, rows in samples.items():
        by_timestamp = {float(point["ts"]): float(point["price"]) for point in updated.get(symbol, [])}
        for timestamp, price in rows:
            try:
                timestamp, price = float(timestamp), float(price)
            except (TypeError, ValueError, OverflowError):
                continue
            if timestamp > 0 and price > 0:
                by_timestamp[timestamp] = price
        updated[symbol] = [
            {"ts": timestamp, "price": price}
            for timestamp, price in sorted(by_timestamp.items())[-max_points:]
        ]
    return updated


def _sample_at(points: list[dict[str, float]], target: float, tolerance: float) -> float | None:
    if not points:
        return None
    sample = min(points, key=lambda item: abs(item["ts"] - target))
    return float(sample["price"]) if abs(sample["ts"] - target) <= tolerance else None


def _relative_scores(rows: list[dict[str, Any]], raw_key: str, score_key: str, floor: float) -> None:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    for group_rows in groups.values():
        values = [row[raw_key] for row in group_rows]
        center = median(values)
        mad = median([abs(value - center) for value in values])
        for row in group_rows:
            scale = max(1.4826 * mad, float(row.get("scale_floor", floor)))
            row[score_key] = max(-3.0, min(3.0, (row[raw_key] - center) / scale))
            row[f"{raw_key}_class_median"] = center


def calculate_radar(
    history: dict[str, list[dict[str, float]]],
    *,
    now: float | None = None,
    window_minutes: int = 15,
    sample_tolerance_seconds: int = 90,
    history_tolerance_seconds: int = 180,
) -> list[dict[str, Any]]:
    now = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    half_window = 5 * 60
    window_seconds = int(window_minutes) * 60
    raw: list[dict[str, Any]] = []
    for spec in RADAR_ASSETS:
        points = history.get(spec["symbol"], [])
        current = _sample_at(points, now, sample_tolerance_seconds)
        full_base = _sample_at(points, now - window_seconds, history_tolerance_seconds)
        prior_base = _sample_at(points, now - 2 * half_window, history_tolerance_seconds)
        mid_base = _sample_at(points, now - half_window, history_tolerance_seconds)
        if not current or not full_base or not prior_base or not mid_base:
            continue
        if spec.get("kind") == "yield":
            strength = (current - full_base) * 100
            first_leg = (mid_base - prior_base) * 100
            second_leg = (current - mid_base) * 100
            unit, floor = "bps", 0.25
        else:
            strength = (current / full_base - 1) * 100
            first_leg = (mid_base / prior_base - 1) * 100
            second_leg = (current / mid_base - 1) * 100
            unit, floor = "%", 0.02
        raw.append({
            **spec,
            "current": current,
            "strength_raw": strength,
            "acceleration_raw": second_leg - first_leg,
            "unit": unit,
            "scale_floor": floor,
            "window_minutes": int(window_minutes),
        })

    class_sizes: dict[str, int] = defaultdict(int)
    for row in raw:
        class_sizes[row["group"]] += 1
    raw = [row for row in raw if class_sizes[row["group"]] >= 2]

    _relative_scores(raw, "strength_raw", "strength_score", 0.25)
    _relative_scores(raw, "acceleration_raw", "acceleration_score", 0.02)
    for row in raw:
        x, y = row["strength_score"], row["acceleration_score"]
        row["quadrant"] = (
            "Forte e acelerando" if x >= NEUTRAL_BAND and y >= NEUTRAL_BAND else
            "Forte, perdendo impulso" if x >= NEUTRAL_BAND and y <= -NEUTRAL_BAND else
            "Fraco, melhorando" if x <= -NEUTRAL_BAND and y >= NEUTRAL_BAND else
            "Fraco e desacelerando" if x <= -NEUTRAL_BAND and y <= -NEUTRAL_BAND else
            "Neutro / sem confirmação"
        )
    return raw


def market_regime(points: list[dict[str, Any]]) -> str:
    if not points:
        return "Aguardando histórico intradiário suficiente para comparar os ativos."
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for point in points:
        grouped[point["group"]].append(point)
    class_state: dict[str, str] = {}
    for group, rows in grouped.items():
        counts = {state: sum(row["quadrant"] == state for row in rows) for state in (
            "Forte e acelerando", "Forte, perdendo impulso", "Fraco, melhorando", "Fraco e desacelerando"
        )}
        if counts["Forte e acelerando"] > counts["Fraco e desacelerando"] and counts["Forte e acelerando"] > counts["Forte, perdendo impulso"]:
            class_state[group] = "liderança"
        elif counts["Fraco e desacelerando"] > counts["Forte e acelerando"] and counts["Fraco e desacelerando"] > counts["Fraco, melhorando"]:
            class_state[group] = "pressão"
        elif counts["Fraco, melhorando"] > counts["Forte, perdendo impulso"]:
            class_state[group] = "recuperação"
        elif counts["Forte, perdendo impulso"] > counts["Fraco, melhorando"]:
            class_state[group] = "perda de ritmo"
        else:
            class_state[group] = "mista"

    counts = {state: sum(value == state for value in class_state.values()) for state in set(class_state.values())}
    classes = len(class_state)
    leaders, laggards = counts.get("liderança", 0), counts.get("pressão", 0)
    improving, fading = counts.get("recuperação", 0), counts.get("perda de ritmo", 0)
    if leaders > laggards:
        return f"Liderança relativa predomina em {leaders}/{classes} classes; leitura balanceada por classe."
    if laggards > leaders:
        return f"Pressão relativa predomina em {laggards}/{classes} classes; leitura balanceada por classe."
    if improving > fading:
        return f"Recuperação de impulso aparece em mais classes ({improving}/{classes}); força ainda não confirmou."
    if fading > improving:
        return f"Perda de ritmo aparece em mais classes ({fading}/{classes}); observe possível rotação."
    return f"Rotação mista: liderança {leaders}, pressão {laggards}, recuperação {improving}, perda de ritmo {fading} em {classes} classes."
