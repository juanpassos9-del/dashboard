"""Focused real-time quote basket for the dashboard summary page."""

from __future__ import annotations

import time
from typing import Any


SUMMARY_CRYPTO_ASSETS = ("BTC", "ETH", "SOL", "BNB", "AAVE", "LINK", "ONDO", "NEAR")

SUMMARY_CRYPTO_LABELS = {
    "BTC": "Bitcoin",
    "ETH": "Ethereum",
    "SOL": "Solana",
    "BNB": "BNB",
    "AAVE": "Aave",
    "LINK": "Chainlink",
    "ONDO": "Ondo",
    "NEAR": "NEAR",
}


def summary_crypto_subscriptions() -> dict[str, list[dict[str, str]]]:
    """Build Binance/OKX spot subscriptions for all summary assets."""
    return {
        "Binance": [
            {"asset": asset, "instrument": f"{asset}USDT", "market_type": "Spot"}
            for asset in SUMMARY_CRYPTO_ASSETS
        ],
        "OKX": [
            {"asset": asset, "instrument": f"{asset}-USDT", "market_type": "Spot"}
            for asset in SUMMARY_CRYPTO_ASSETS
        ],
    }


def resolve_summary_crypto_quotes(
    latest_quotes: dict[tuple[str, str, str], dict[str, Any]],
    fallback_quotes: list[dict[str, Any]] | None = None,
    *,
    now: float | None = None,
    max_age_seconds: int = 20,
) -> dict[str, dict[str, Any]]:
    """Prefer fresh exchange ticks, then use the cached CryptoDash REST quotes."""
    now = time.time() if now is None else float(now)
    fallbacks = {
        str(row.get("asset") or "").upper(): row
        for row in fallback_quotes or []
        if isinstance(row, dict) and row.get("asset")
    }
    resolved: dict[str, dict[str, Any]] = {}
    for asset in SUMMARY_CRYPTO_ASSETS:
        for provider, instrument in (("Binance", f"{asset}USDT"), ("OKX", f"{asset}-USDT")):
            tick = latest_quotes.get((provider, asset, "Spot")) or {}
            try:
                age = max(0.0, now - float(tick.get("received_at")))
                price = float(tick.get("price"))
            except (TypeError, ValueError, OverflowError):
                continue
            if age > max_age_seconds or price <= 0:
                continue
            resolved[asset] = {
                **tick,
                "asset": asset,
                "price": price,
                "change_24h": tick.get("change_pct_24h"),
                "change_basis": "exchange_rolling_24h",
                "exchange": provider,
                "instrument": instrument,
                "market_type": "Spot",
                "source": f"{provider} WebSocket",
                "age_seconds": int(age),
                "is_realtime": True,
            }
            break
        if asset in resolved:
            continue
        fallback = fallbacks.get(asset)
        if fallback:
            resolved[asset] = {
                **fallback,
                "asset": asset,
                "change_24h": fallback.get("change_pct_24h"),
                "change_basis": "exchange_rolling_24h",
                "source": f"{fallback.get('exchange') or 'CryptoDash'} REST fallback",
                "is_realtime": False,
            }
    return resolved
