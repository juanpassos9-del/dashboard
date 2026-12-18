"""Fresh WebSocket FX quotes used by the summary cross-asset view."""

from __future__ import annotations

import time
from typing import Any


SUMMARY_FX_ASSETS = ("USDJPY",)
SUMMARY_FX_LABELS = {"USDJPY": "USD/JPY"}


def summary_fx_subscriptions() -> dict[str, list[dict[str, str | None]]]:
    """Build focused BingX subscriptions from the shared realtime instrument map."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    rows = []
    for asset in SUMMARY_FX_ASSETS:
        mapping = next((
            row for provider, row in GLOBAL_REALTIME_MAP.get("JPY=X", ())
            if provider == "BingX" and row["asset"] == asset
        ), None)
        if mapping:
            rows.append(dict(mapping))
    return {"BingX": rows}


def resolve_summary_fx_quotes(
    latest_quotes: dict[tuple[str, str, str], dict[str, Any]],
    *,
    now: float | None = None,
    max_age_seconds: int = 20,
) -> dict[str, dict[str, Any]]:
    """Return fresh mapped BingX FX ticks only; never fall back to delayed quotes."""
    from execution.market_realtime import GLOBAL_REALTIME_MAP

    now = time.time() if now is None else float(now)
    resolved: dict[str, dict[str, Any]] = {}
    for asset in SUMMARY_FX_ASSETS:
        mapping = next((
            row for provider, row in GLOBAL_REALTIME_MAP.get("JPY=X", ())
            if provider == "BingX" and row["asset"] == asset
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
            "name": SUMMARY_FX_LABELS[asset],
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
            "mapping_note": "Índice Forex perpétuo USD/JPY da BingX; proxy, não mercado spot.",
            "source": "BingX WebSocket",
            "age_seconds": int(age),
            "is_realtime": True,
        }
    return resolved
