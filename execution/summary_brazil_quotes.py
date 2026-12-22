"""Fresh BingX Brazilian ADR proxy quotes used by the dashboard summary."""

from __future__ import annotations

import time
from typing import Any


SUMMARY_BRAZIL_ASSETS = ("PBR",)
SUMMARY_BRAZIL_LABELS = {"PBR": "Petrobras · ADR"}


def summary_brazil_subscriptions() -> dict[str, list[dict[str, str | None]]]:
    """Subscribe only to the active Petrobras ADR perpetual mapped in the app."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    rows = []
    for asset in SUMMARY_BRAZIL_ASSETS:
        mapping = next((
            row for provider, row in GLOBAL_REALTIME_MAP.get(asset, ())
            if provider == "BingX"
        ), None)
        if mapping:
            rows.append(dict(mapping))
    return {"BingX": rows}


def resolve_summary_brazil_quotes(
    latest_quotes: dict[tuple[str, str, str], dict[str, Any]],
    *,
    now: float | None = None,
    max_age_seconds: int = 20,
) -> dict[str, dict[str, Any]]:
    """Return fresh mapped BingX ADR ticks only; never substitute delayed B3 data."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    now = time.time() if now is None else float(now)
    resolved: dict[str, dict[str, Any]] = {}
    for asset in SUMMARY_BRAZIL_ASSETS:
        mapping = next((
            row for provider, row in GLOBAL_REALTIME_MAP.get(asset, ())
            if provider == "BingX"
        ), None)
        if not mapping:
            continue
        tick = latest_quotes.get(("BingX", mapping["asset"], mapping["market_type"])) or {}
        try:
            age = max(0.0, now - float(tick["received_at"]))
            price = float(tick["price"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if age > max_age_seconds or price <= 0:
            continue

        change = tick.get("change_pct_24h")
        try:
            change = float(change)
            previous = price / (1 + change / 100) if 1 + change / 100 > 0 else None
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            change, previous = None, None
        resolved[asset] = {
            **tick,
            "asset": asset,
            "symbol": asset,
            "name": SUMMARY_BRAZIL_LABELS[asset],
            "price": price,
            "prev_close": previous,
            "previous_close": previous,
            "change_24h": change,
            "change_basis": "exchange_rolling_24h",
            "exchange": "BingX",
            "instrument": mapping["instrument"],
            "source_symbol": mapping["instrument"],
            "market_type": mapping["market_type"],
            "instrument_type": "synthetic_perpetual",
            "mapping_note": mapping.get("mapping_note") or "Perpétuo referenciado ao ADR PBR; não representa PETR4 na B3.",
            "source": "BingX WebSocket",
            "age_seconds": int(age),
            "is_realtime": True,
        }
    return resolved
