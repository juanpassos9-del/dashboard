"""Intraday, class-relative rotation metrics for the dashboard summary."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from statistics import median
from typing import Any


RADAR_ASSETS: tuple[dict[str, Any], ...] = (
    {"symbol": "^GSPC", "label": "S&P 500", "group": "Índices", "aliases": ("^GSPC", "S&P 500", "SPX")},
    {"symbol": "^IXIC", "label": "Nasdaq", "group": "Índices", "aliases": ("^IXIC", "NASDAQ", "NASDAQ 100")},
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
) -> list[dict[str, Any]]:
    now = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    half_window = 5 * 60
    window_seconds = int(window_minutes) * 60
    raw: list[dict[str, Any]] = []
    for spec in RADAR_ASSETS:
        points = history.get(spec["symbol"], [])
        current = _sample_at(points, now, sample_tolerance_seconds)
        full_base = _sample_at(points, now - window_seconds, sample_tolerance_seconds)
        prior_base = _sample_at(points, now - 2 * half_window, sample_tolerance_seconds)
        mid_base = _sample_at(points, now - half_window, sample_tolerance_seconds)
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
            "Forte e acelerando" if x >= 0 and y >= 0 else
            "Forte, perdendo impulso" if x >= 0 else
            "Fraco, melhorando" if y >= 0 else
            "Fraco e desacelerando"
        )
    return raw


def market_regime(points: list[dict[str, Any]]) -> str:
    if not points:
        return "Aguardando histórico intradiário suficiente para comparar os ativos."
    leaders = sum(point["quadrant"] == "Forte e acelerando" for point in points)
    laggards = sum(point["quadrant"] == "Fraco e desacelerando" for point in points)
    improving = sum(point["quadrant"] == "Fraco, melhorando" for point in points)
    fading = sum(point["quadrant"] == "Forte, perdendo impulso" for point in points)
    if leaders > laggards and leaders >= max(2, len(points) * 0.25):
        return "O impulso positivo está se ampliando entre os ativos com dados válidos."
    if laggards > leaders and laggards >= max(2, len(points) * 0.25):
        return "A perda de força está disseminada; confirme a leitura por classe e sessão."
    if improving > fading:
        return "Há ativos fracos tentando ganhar impulso, mas a força relativa ainda não virou."
    if fading > improving:
        return "Parte dos líderes perde aceleração; observe se a rotação se espalha."
    return "Rotação mista, sem predominância clara entre força e aceleração."
