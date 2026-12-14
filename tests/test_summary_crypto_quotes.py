from execution.summary_crypto_quotes import (
    SUMMARY_CRYPTO_ASSETS,
    resolve_summary_crypto_quotes,
    summary_crypto_subscriptions,
)


def test_summary_crypto_subscriptions_cover_requested_assets_on_binance_and_okx():
    subscriptions = summary_crypto_subscriptions()
    assert set(SUMMARY_CRYPTO_ASSETS) == {row["asset"] for row in subscriptions["Binance"]}
    assert set(SUMMARY_CRYPTO_ASSETS) == {row["asset"] for row in subscriptions["OKX"]}
    assert next(row for row in subscriptions["Binance"] if row["asset"] == "ONDO")["instrument"] == "ONDOUSDT"
    assert next(row for row in subscriptions["OKX"] if row["asset"] == "AAVE")["instrument"] == "AAVE-USDT"


def test_summary_quotes_prefer_fresh_websocket_over_rest_fallback():
    latest = {
        ("OKX", "ETH", "Spot"): {"price": 3200, "received_at": 98, "change_pct_24h": 1.2},
    }
    fallback = [{"asset": "ETH", "price": 3190, "exchange": "Binance", "change_pct_24h": 0.8}]

    result = resolve_summary_crypto_quotes(latest, fallback, now=100)

    assert result["ETH"]["price"] == 3200
    assert result["ETH"]["source"] == "OKX WebSocket"
    assert result["ETH"]["is_realtime"] is True
    assert result["ETH"]["change_24h"] == 1.2
    assert result["ETH"]["change_basis"] == "exchange_rolling_24h"


def test_summary_quotes_reject_stale_ticks_and_mark_rest_fallback():
    latest = {
        ("Binance", "BTC", "Spot"): {"price": 60000, "received_at": 50},
    }
    fallback = [{"asset": "BTC", "price": 59900, "exchange": "OKX", "age_seconds": 8}]

    result = resolve_summary_crypto_quotes(latest, fallback, now=100)

    assert result["BTC"]["price"] == 59900
    assert result["BTC"]["source"] == "OKX REST fallback"
    assert result["BTC"]["is_realtime"] is False
    assert result["BTC"]["change_basis"] == "exchange_rolling_24h"
