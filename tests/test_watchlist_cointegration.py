import numpy as np
import pandas as pd
import pytest

from execution.watchlist_quant import (
    _cointegration_signals,
    _fresh_realtime_prices,
    _snapshot,
)


def test_engle_granger_finds_cointegrated_log_price_pair():
    rng = np.random.default_rng(41)
    observations = 240
    log_b = np.cumsum(rng.normal(0, 0.012, observations)) + 4.0
    noise = np.zeros(observations)
    innovations = rng.normal(0, 0.012, observations)
    for index in range(1, observations):
        noise[index] = 0.55 * noise[index - 1] + innovations[index]
    log_a = 0.8 + 1.25 * log_b + noise
    log_c = 4.0 + np.cumsum(rng.normal(0, 0.012, observations))
    dates = pd.date_range("2025-01-01", periods=observations, freq="B")
    frames = {
        ticker: pd.DataFrame({"Close": np.exp(values), "Adj Close": np.exp(values)}, index=dates)
        for ticker, values in (("A", log_a), ("B", log_b), ("C", log_c))
    }
    universe = [
        {"ticker": "A", "symbol": "AAA", "block": "EUA"},
        {"ticker": "B", "symbol": "BBB", "block": "EUA"},
        {"ticker": "C", "symbol": "CCC", "block": "EUA"},
    ]

    signals = _cointegration_signals(universe, frames)

    pair = next(row for row in signals if row["pair"] == "AAA / BBB")
    assert pair["q_value"] <= 0.10
    assert pair["observations"] == observations
    assert pair["hedge_ratio"] == pytest.approx(1.25, abs=0.15)
    assert pair["entry_zscore"] == 1.5
    assert "alvo e invalidação não definidos" in pair["spread_levels"]


def test_cointegration_does_not_compare_across_asset_blocks():
    rng = np.random.default_rng(7)
    values = np.exp(np.cumsum(rng.normal(0, 0.01, 150)))
    dates = pd.date_range("2025-01-01", periods=len(values), freq="B")
    frames = {
        ticker: pd.DataFrame({"Close": values, "Adj Close": values}, index=dates)
        for ticker in ("A", "B")
    }
    universe = [
        {"ticker": "A", "symbol": "AAA", "block": "EUA"},
        {"ticker": "B", "symbol": "BBB", "block": "Cripto"},
    ]

    assert _cointegration_signals(universe, frames) == []


def test_fresh_realtime_prices_only_accepts_fresh_exact_asset_matches():
    universe = [{"ticker": "BTC-USD", "symbol": "BTC", "aliases": ["BTCUSDT"], "block": "Cripto"}]
    data = {
        "categories": {
            "Cripto": [
                {
                    "symbol": "BTC-USD", "source_symbol": "BTCUSDT",
                    "price": 101.5, "source": "Binance WebSocket",
                    "age_seconds": 3, "is_realtime": True,
                    "market_type": "Perpetual",
                },
                {
                    "symbol": "BTC-USD", "price": 999,
                    "age_seconds": 60, "is_realtime": True,
                },
            ]
        }
    }

    quotes = _fresh_realtime_prices(data, universe)

    assert quotes["BTC-USD"]["price"] == 101.5
    assert quotes["BTC-USD"]["market_type"] == "Perpetual"


def test_snapshot_uses_live_mark_without_replacing_daily_history():
    close = pd.Series(np.linspace(90, 100, 100))
    frame = pd.DataFrame({
        "Close": close,
        "High": close + 1,
        "Low": close - 1,
    })
    asset = {"ticker": "TEST", "symbol": "TST", "block": "EUA"}

    snapshot = _snapshot(asset, frame, {"price": 110, "source": "Hyperliquid WebSocket", "age_seconds": 2})

    assert snapshot["price"] == 110
    assert snapshot["is_realtime"] is True
    assert snapshot["price_source"] == "Hyperliquid WebSocket"
    assert snapshot["ret20"] > 0
    assert snapshot["ma200"] is None
    assert snapshot["vol252"] is None
    assert snapshot["vol_ratio"] is None
    assert snapshot["sigma252"] is None
    assert snapshot["history_observations"] == 100
    assert frame["Close"].iloc[-1] == 100


def test_snapshot_only_publishes_full_252_day_metrics_with_full_history():
    close = pd.Series(np.linspace(90, 120, 252))
    frame = pd.DataFrame({"Close": close, "High": close + 1, "Low": close - 1})
    asset = {"ticker": "TEST", "symbol": "TST", "block": "EUA"}

    snapshot = _snapshot(asset, frame)

    assert snapshot["ma200"] is not None
    assert snapshot["vol252"] is not None
    assert snapshot["vol_ratio"] is not None
    assert snapshot["sigma252"] is not None
