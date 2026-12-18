"""Fresh Hyperliquid stock-perpetual quotes for the dashboard summary."""

from __future__ import annotations

import time
from typing import Any


SUMMARY_TECH_ASSETS = ("AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "TSLA", "AVGO")

SUMMARY_TECH_LABELS = {
    "AAPL": "Apple (AAPL)",
    "MSFT": "Microsoft (MSFT)",
    "GOOGL": "Alphabet (GOOGL)",
    "AMZN": "Amazon (AMZN)",
    "META": "Meta (META)",
    "NVDA": "NVIDIA (NVDA)",
    "TSLA": "Tesla (TSLA)",
    "AVGO": "Broadcom (AVGO)",
}


def summary_tech_subscriptions() -> dict[str, list[dict[str, str | None]]]:
    """Subscribe only to the Hyperliquid HIP-3 equity proxies in this basket."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    rows = []
    for asset in SUMMARY_TECH_ASSETS:
        for provider, mapping in GLOBAL_REALTIME_MAP.get(asset, ()):
            if provider == "Hyperliquid":
                rows.append(dict(mapping))
                break
    return {"Hyperliquid": rows}


def resolve_summary_tech_quotes(
    latest_quotes: dict[tuple[str, str, str], dict[str, Any]],
    *,
    now: float | None = None,
    max_age_seconds: int = 20,
) -> dict[str, dict[str, Any]]:
    """Return only fresh Hyperliquid ticks; never substitute delayed stock data."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    now = time.time() if now is None else float(now)
    resolved: dict[str, dict[str, Any]] = {}
    for asset in SUMMARY_TECH_ASSETS:
        mapping = next((
            row for provider, row in GLOBAL_REALTIME_MAP.get(asset, ())
            if provider == "Hyperliquid"
        ), None)
        if not mapping:
            continue
        tick = latest_quotes.get(("Hyperliquid", mapping["asset"], mapping["market_type"])) or {}
        try:
            age = max(0.0, now - float(tick["received_at"]))
            price = float(tick["price"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if age > max_age_seconds or price <= 0:
            continue

        previous_price = tick.get("previous_price")
        try:
            previous_price = float(previous_price)
            if previous_price <= 0:
                previous_price = None
        except (TypeError, ValueError, OverflowError):
            previous_price = None
        change = tick.get("change_pct_24h")
        resolved[asset] = {
            **tick,
            "asset": asset,
            "symbol": asset,
            "name": SUMMARY_TECH_LABELS[asset],
            "price": price,
            "previous_price": previous_price,
            "prev_close": previous_price,
            "change_24h": change,
            "change_basis": "exchange_rolling_24h",
            "exchange": "Hyperliquid",
            "instrument": mapping["instrument"],
            "source_symbol": mapping["instrument"],
            "market_type": mapping["market_type"],
            "instrument_type": "synthetic_perpetual",
            "mapping_note": mapping.get("mapping_note") or "Perpétuo sintético HIP-3 referenciado à ação; não é ação à vista.",
            "source": "Hyperliquid WebSocket",
            "age_seconds": int(age),
            "is_realtime": True,
        }
    return resolved
