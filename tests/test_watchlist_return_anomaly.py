import numpy as np
import pandas as pd

from execution.watchlist_quant import _pairs_signals, _return_anomaly_signal


def _benchmark_frames():
    rng = np.random.default_rng(112)
    nasdaq_returns = rng.normal(0.0005, 0.007, 150)
    spx_returns = 1.15 * nasdaq_returns + rng.normal(0, 0.001, 150)
    nasdaq = 100 * np.cumprod(1 + nasdaq_returns)
    spx = 4000 * np.cumprod(1 + spx_returns)
    dates = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=1), periods=150)
    return {
        "^GSPC": pd.DataFrame({"Close": spx}, index=dates),
        "^IXIC": pd.DataFrame({"Close": nasdaq}, index=dates),
    }


def test_return_anomaly_flags_sp500_outperformance_with_fresh_live_pair():
    frames = _benchmark_frames()
    spx_close = frames["^GSPC"]["Close"].iloc[-1]
    nasdaq_close = frames["^IXIC"]["Close"].iloc[-1]
    live = {
        "^GSPC": {"price": spx_close * 1.035, "source": "BingX WebSocket"},
        "^IXIC": {"price": nasdaq_close * 1.001, "source": "BingX WebSocket"},
    }

    result = _return_anomaly_signal(frames, live)

    assert result["ready"] is True
    assert result["price_mode"] == "WebSocket · proxy perpétuo"
    assert result["zscore"] > 1.5
    assert result["long"] == "Nasdaq 100"
    assert result["short"] == "S&P 500"
    assert result["anomaly_asset"] == "S&P 500"
    assert "par em observação" in result["action_guidance"]
    assert result["chart_points"]


def test_return_anomaly_falls_back_to_daily_when_one_live_leg_is_missing():
    result = _return_anomaly_signal(
        _benchmark_frames(),
        {"^GSPC": {"price": 5000, "source": "BingX WebSocket"}},
    )

    assert result["ready"] is True
    assert result["price_mode"] == "Yahoo · último candle diário"
    assert result["quote_sources"] == {}


def test_return_anomaly_explains_reverse_pair_when_spx_lags_nasdaq():
    frames = _benchmark_frames()
    spx_close = frames["^GSPC"]["Close"].iloc[-1]
    nasdaq_close = frames["^IXIC"]["Close"].iloc[-1]
    live = {
        "^GSPC": {"price": spx_close * 0.997, "source": "BingX WebSocket"},
        "^IXIC": {"price": nasdaq_close * 1.03, "source": "BingX WebSocket"},
    }

    result = _return_anomaly_signal(frames, live)

    assert result["zscore"] < -1.5
    assert result["anomaly_asset"] == "Nasdaq 100"
    assert result["long"] == "S&P 500"
    assert result["short"] == "Nasdaq 100"
    assert "começar a subir em direção a zero" in result["action_guidance"]


def test_return_anomaly_does_not_suggest_pair_inside_normal_band():
    frames = _benchmark_frames()
    live = {
        ticker: {"price": frame["Close"].iloc[-1], "source": "BingX WebSocket"}
        for ticker, frame in frames.items()
    }

    result = _return_anomaly_signal(frames, live)

    assert abs(result["zscore"]) < result["threshold"]
    assert result["anomaly_asset"] == "Nenhum"
    assert result["long"] == result["short"] == "—"
    assert "Sem par sugerido" in result["action_guidance"]


def test_pairs_quant_ignores_added_benchmark_series_outside_its_universe():
    rng = np.random.default_rng(72)
    dates = pd.bdate_range("2025-01-01", periods=100)
    base = np.exp(np.cumsum(rng.normal(0, 0.01, len(dates))))
    frames = {
        "A": pd.DataFrame({"Close": base}, index=dates),
        "B": pd.DataFrame({"Close": base * (1 + np.linspace(0, 0.15, len(dates)))}, index=dates),
        "^GSPC": pd.DataFrame({"Close": base * 10}, index=dates),
        "^IXIC": pd.DataFrame({"Close": base * 11}, index=dates),
    }
    universe = [
        {"ticker": "A", "symbol": "AAA", "block": "EUA"},
        {"ticker": "B", "symbol": "BBB", "block": "EUA"},
    ]

    rows = _pairs_signals(universe, frames)

    assert all("^GSPC" not in row["pair"] and "^IXIC" not in row["pair"] for row in rows)
