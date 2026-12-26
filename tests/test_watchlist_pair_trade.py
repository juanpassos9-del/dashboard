import numpy as np
import pandas as pd

from execution.watchlist_quant import _benchmark_pair_trade


def _cointegrated_frames(seed=53, observations=220):
    rng = np.random.default_rng(seed)
    log_nasdaq = 8 + np.cumsum(rng.normal(0, 0.009, observations))
    noise = np.zeros(observations)
    innovations = rng.normal(0, 0.008, observations)
    for index in range(1, observations):
        noise[index] = 0.45 * noise[index - 1] + innovations[index]
    log_spx = 1.2 + 1.08 * log_nasdaq + noise
    dates = pd.bdate_range("2025-01-01", periods=observations)
    return {
        "^GSPC": pd.DataFrame({"Close": np.exp(log_spx)}, index=dates),
        "^IXIC": pd.DataFrame({"Close": np.exp(log_nasdaq)}, index=dates),
    }


def _live_prices_for_target_z(frames, target_z):
    result = _benchmark_pair_trade(frames)
    assert result["ready"] is True
    spx = float(frames["^GSPC"]["Close"].iloc[-1])
    nasdaq = float(frames["^IXIC"]["Close"].iloc[-1])
    spread = np.log(frames["^GSPC"]["Close"].to_numpy()) - (
        np.polyfit(np.log(frames["^IXIC"]["Close"].to_numpy()), np.log(frames["^GSPC"]["Close"].to_numpy()), 1)[1]
        + result["beta"] * np.log(frames["^IXIC"]["Close"].to_numpy())
    )
    recent = spread[-80:]
    mean = float(np.mean(recent))
    std = float(np.std(recent, ddof=1))
    offset = (target_z - (spread[-1] - mean) / std) * std
    return {
        "^GSPC": {"price": spx * float(np.exp(offset)), "source": "Test WebSocket"},
        "^IXIC": {"price": nasdaq, "source": "Test WebSocket"},
    }


def test_pair_trade_positive_spread_suggests_short_spx_long_nasdaq():
    frames = _cointegrated_frames()
    result = _benchmark_pair_trade(frames, _live_prices_for_target_z(frames, 2.4))

    assert result["ready"] is True
    assert result["cointegrated"] is True
    assert result["direction"] == "SHORT spread"
    assert result["short"] == "S&P 500"
    assert result["long"] == "Nasdaq 100"
    assert result["price_mode"].startswith("WebSocket")


def test_pair_trade_negative_spread_suggests_long_spx_short_nasdaq():
    frames = _cointegrated_frames()
    result = _benchmark_pair_trade(frames, _live_prices_for_target_z(frames, -2.4))

    assert result["ready"] is True
    assert result["cointegrated"] is True
    assert result["direction"] == "LONG spread"
    assert result["long"] == "S&P 500"
    assert result["short"] == "Nasdaq 100"


def test_pair_trade_uses_daily_fallback_without_both_live_legs():
    result = _benchmark_pair_trade(
        _cointegrated_frames(),
        {"^GSPC": {"price": 5000, "source": "Test WebSocket"}},
    )

    assert result["ready"] is True
    assert result["price_mode"] == "Yahoo · último candle diário"
    assert result["quote_sources"] == {}


def test_pair_trade_does_not_suggest_legs_when_cointegration_is_not_confirmed():
    rng = np.random.default_rng(901)
    observations = 220
    dates = pd.bdate_range("2025-01-01", periods=observations)
    frames = {
        "^GSPC": pd.DataFrame({"Close": np.exp(8 + np.cumsum(rng.normal(0, 0.02, observations)))}, index=dates),
        "^IXIC": pd.DataFrame({"Close": np.exp(8 + np.cumsum(rng.normal(0, 0.02, observations)))}, index=dates),
    }

    result = _benchmark_pair_trade(frames)

    assert result["ready"] is True
    assert result["cointegrated"] is False
    assert result["direction"] == "Aguardar"
    assert result["long"] == result["short"] == "—"


def test_pair_trade_requires_aligned_history():
    result = _benchmark_pair_trade({"^GSPC": _cointegrated_frames()["^GSPC"]})

    assert result["ready"] is False
    assert "histórico diário" in result["reason"].lower()
