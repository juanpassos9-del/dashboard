from execution.market_rotation_radar import (
    append_live_samples,
    calculate_radar,
    market_regime,
    merge_historical_samples,
    resolve_live_quotes,
)


def test_resolver_accepts_only_fresh_websocket_data():
    global_data = {"categories": {"Stocks": [
        {"symbol": "AAPL", "price": 200, "is_realtime": True, "age_seconds": 5, "source": "Binance WebSocket"},
        {"symbol": "MSFT", "price": 400, "is_realtime": True, "age_seconds": 120, "source": "OKX WebSocket"},
        {"symbol": "NVDA", "price": 100, "is_realtime": False, "age_seconds": 2, "source": "Yahoo"},
    ]}}

    resolved = resolve_live_quotes(global_data, {})

    assert "AAPL" in resolved
    assert "MSFT" not in resolved
    assert "NVDA" not in resolved


def test_sample_buffer_respects_minimum_interval_and_retention():
    initial = {"AAPL": [{"ts": 90, "price": 10.0}]}
    quote = {"AAPL": {"price": 11.0}}

    too_soon = append_live_samples(initial, quote, now=110, min_interval_seconds=30)
    appended = append_live_samples(initial, quote, now=120, min_interval_seconds=30)

    assert len(too_soon["AAPL"]) == 1
    assert len(appended["AAPL"]) == 2
    assert appended["AAPL"][-1] == {"ts": 120.0, "price": 11.0}


def test_historical_candles_merge_once_and_keep_timestamp_order():
    initial = {"^GSPC": [{"ts": 200, "price": 101.0}]}
    candles = {"^GSPC": [(100, 99.0), (200, 101.5), (150, 100.0)]}

    result = merge_historical_samples(initial, candles)

    assert result["^GSPC"] == [
        {"ts": 100.0, "price": 99.0},
        {"ts": 150.0, "price": 100.0},
        {"ts": 200.0, "price": 101.5},
    ]


def test_radar_calculates_relative_strength_and_acceleration_by_class():
    now = 10_000.0
    history = {
        "AAPL": [
            {"ts": now - 900, "price": 100.0},
            {"ts": now - 600, "price": 100.5},
            {"ts": now - 300, "price": 101.0},
            {"ts": now, "price": 102.0},
        ],
        "MSFT": [
            {"ts": now - 900, "price": 100.0},
            {"ts": now - 600, "price": 99.5},
            {"ts": now - 300, "price": 99.0},
            {"ts": now, "price": 98.0},
        ],
    }

    result = calculate_radar(history, now=now, window_minutes=15)
    by_symbol = {row["symbol"]: row for row in result}

    assert set(by_symbol) == {"AAPL", "MSFT"}
    assert by_symbol["AAPL"]["strength_score"] > 0
    assert by_symbol["MSFT"]["strength_score"] < 0
    assert by_symbol["AAPL"]["acceleration_score"] > 0
    assert by_symbol["MSFT"]["acceleration_score"] < 0
    assert by_symbol["AAPL"]["quadrant"] == "Forte e acelerando"
    assert by_symbol["MSFT"]["quadrant"] == "Fraco e desacelerando"


def test_radar_omits_incomplete_history_instead_of_fabricating_zero():
    now = 10_000.0
    result = calculate_radar(
        {"AAPL": [{"ts": now - 60, "price": 100}, {"ts": now, "price": 101}]},
        now=now,
        window_minutes=15,
    )

    assert result == []


def test_equal_prices_are_classified_neutral_not_as_accelerating():
    now = 10_000.0
    history = {
        symbol: [{"ts": now - 900, "price": 100}, {"ts": now - 600, "price": 100},
                 {"ts": now - 300, "price": 100}, {"ts": now, "price": 100}]
        for symbol in ("AAPL", "MSFT")
    }

    result = calculate_radar(history, now=now, window_minutes=15)

    assert len(result) == 2
    assert {row["quadrant"] for row in result} == {"Neutro / sem confirmação"}


def test_market_regime_weights_classes_equally_not_each_asset_equally():
    points = [
        {"group": "Ações EUA", "quadrant": "Forte e acelerando"},
        {"group": "Ações EUA", "quadrant": "Forte e acelerando"},
        {"group": "Ações EUA", "quadrant": "Forte e acelerando"},
        {"group": "Ações EUA", "quadrant": "Fraco e desacelerando"},
        {"group": "Cripto", "quadrant": "Forte e acelerando"},
        {"group": "Cripto", "quadrant": "Fraco e desacelerando"},
        {"group": "Treasuries", "quadrant": "Fraco e desacelerando"},
    ]

    result = market_regime(points)

    assert "Rotação mista" in result
