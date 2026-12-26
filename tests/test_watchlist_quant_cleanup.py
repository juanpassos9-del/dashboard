import numpy as np
import pandas as pd

from execution import watchlist_quant


def test_watchlist_payload_only_exposes_current_quant_screens(monkeypatch):
    rng = np.random.default_rng(23)
    dates = pd.bdate_range("2025-01-01", periods=160)
    universe = [{"ticker": "TEST", "symbol": "TST", "block": "EUA"}]
    monkeypatch.setattr(watchlist_quant, "_asset_universe", lambda: universe)

    def frame(start, returns):
        close = start * np.cumprod(1 + returns)
        return pd.DataFrame({"Close": close, "High": close * 1.01, "Low": close * 0.99}, index=dates)

    test_returns = rng.normal(0.0004, 0.012, len(dates))
    spx_returns = rng.normal(0.0003, 0.009, len(dates))
    nasdaq_returns = 1.1 * spx_returns + rng.normal(0, 0.003, len(dates))
    payload = watchlist_quant.build_watchlist_quant(
        history_frames={
            "TEST": frame(100, test_returns),
            "^GSPC": frame(5000, spx_returns),
            "^IXIC": frame(18000, nasdaq_returns),
        }
    )

    assert {"momentum", "mean_reversion", "cointegration", "benchmark_pair_trade", "return_anomaly", "volatility"} <= payload.keys()
    assert not {"pairs", "event_driven", "crypto_quant", "summary"} & payload.keys()
    assert payload["momentum"]
    assert "price_source" in payload["momentum"][0]
    assert not {"score", "entry", "stop", "target"} & payload["momentum"][0].keys()
