from execution.summary_fx_quotes import (
    resolve_summary_fx_quotes,
    summary_fx_subscriptions,
)


def test_summary_fx_subscription_uses_live_bingx_usdjpy_contract():
    subscriptions = summary_fx_subscriptions()

    assert subscriptions["BingX"] == [{
        "asset": "USDJPY",
        "instrument": "NCFXUSD2JPY-USDT",
        "market_type": "Índice Forex perpétuo",
        "mapping_note": "",
        "dex": None,
        "quote_unit": None,
    }]


def test_summary_fx_accepts_fresh_usdjpy_websocket_tick():
    latest = {
        ("BingX", "USDJPY", "Índice Forex perpétuo"): {
            "price": 150.0,
            "change_pct_24h": 1.0,
            "received_at": 98,
        }
    }

    result = resolve_summary_fx_quotes(latest, now=100)

    assert result["USDJPY"]["price"] == 150.0
    assert result["USDJPY"]["prev_close"] == 150 / 1.01
    assert result["USDJPY"]["source"] == "BingX WebSocket"
    assert result["USDJPY"]["is_realtime"] is True
    assert result["USDJPY"]["instrument_type"] == "synthetic_perpetual"


def test_summary_fx_rejects_stale_usdjpy_without_delayed_fallback():
    latest = {
        ("BingX", "USDJPY", "Índice Forex perpétuo"): {
            "price": 150.0,
            "received_at": 70,
        }
    }

    assert resolve_summary_fx_quotes(latest, now=100) == {}
