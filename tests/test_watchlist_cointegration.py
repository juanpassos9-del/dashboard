import numpy as np
import pandas as pd
import pytest

from execution.watchlist_quant import _cointegration_signals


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
