from execution.market_realtime import GLOBAL_REALTIME_MAP
from execution.summary_brazil_quotes import (
    SUMMARY_BRAZIL_ASSETS,
    resolve_summary_brazil_quotes,
    summary_brazil_subscriptions,
)


def test_summary_brazil_subscription_uses_bingx_pbr_perpetual():
    subscriptions = summary_brazil_subscriptions()

    assert SUMMARY_BRAZIL_ASSETS == ("PBR",)
    assert subscriptions["BingX"] == [next(
        row for provider, row in GLOBAL_REALTIME_MAP["PBR"] if provider == "BingX"
    )]
    assert subscriptions["BingX"][0]["instrument"] == "NCSKPBR2USD-USDT"


def test_summary_brazil_quotes_accept_only_fresh_bingx_ticks():
    mapping = next(row for provider, row in GLOBAL_REALTIME_MAP["PBR"] if provider == "BingX")
    key = ("BingX", mapping["asset"], mapping["market_type"])
    latest = {
        key: {
            "price": 16.5,
            "change_pct_24h": 2.0,
            "received_at": 98,
        }
    }

    result = resolve_summary_brazil_quotes(latest, now=100)

    assert result["PBR"]["price"] == 16.5
    assert result["PBR"]["source"] == "BingX WebSocket"
    assert result["PBR"]["change_basis"] == "exchange_rolling_24h"
    assert result["PBR"]["instrument_type"] == "synthetic_perpetual"
    assert result["PBR"]["is_realtime"] is True


def test_summary_brazil_quotes_reject_stale_ticks_without_fallback():
    mapping = next(row for provider, row in GLOBAL_REALTIME_MAP["PBR"] if provider == "BingX")
    key = ("BingX", mapping["asset"], mapping["market_type"])

    assert resolve_summary_brazil_quotes({key: {"price": 16.5, "received_at": 70}}, now=100) == {}
