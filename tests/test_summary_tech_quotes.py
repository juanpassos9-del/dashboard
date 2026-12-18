from execution.market_realtime import GLOBAL_REALTIME_MAP
from execution.summary_tech_quotes import (
    SUMMARY_TECH_ASSETS,
    resolve_summary_tech_quotes,
    summary_tech_subscriptions,
)


def test_summary_tech_subscriptions_use_hyperliquid_perpetuals_for_eight_stocks():
    subscriptions = summary_tech_subscriptions()

    assert len(SUMMARY_TECH_ASSETS) == 8
    assert {row["instrument"] for row in subscriptions["Hyperliquid"]} == {
        f"xyz:{asset}" for asset in SUMMARY_TECH_ASSETS
    }
    assert all("sintético" in row["mapping_note"] for row in subscriptions["Hyperliquid"])


def test_summary_tech_quotes_accept_only_fresh_hyperliquid_ticks():
    mapping = next(row for provider, row in GLOBAL_REALTIME_MAP["AVGO"] if provider == "Hyperliquid")
    key = ("Hyperliquid", mapping["asset"], mapping["market_type"])
    latest = {
        key: {
            "price": 350.0,
            "previous_price": 340.0,
            "change_pct_24h": 2.94,
            "received_at": 98,
        }
    }

    result = resolve_summary_tech_quotes(latest, now=100)

    assert tuple(result) == ("AVGO",)
    assert result["AVGO"]["price"] == 350.0
    assert result["AVGO"]["prev_close"] == 340.0
    assert result["AVGO"]["source"] == "Hyperliquid WebSocket"
    assert result["AVGO"]["change_basis"] == "exchange_rolling_24h"
    assert result["AVGO"]["instrument_type"] == "synthetic_perpetual"
    assert result["AVGO"]["is_realtime"] is True


def test_summary_tech_quotes_reject_stale_ticks_without_delayed_fallback():
    mapping = next(row for provider, row in GLOBAL_REALTIME_MAP["AAPL"] if provider == "Hyperliquid")
    key = ("Hyperliquid", mapping["asset"], mapping["market_type"])
    latest = {key: {"price": 200.0, "received_at": 70}}

    assert resolve_summary_tech_quotes(latest, now=100) == {}
