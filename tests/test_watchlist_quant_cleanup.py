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
    assert {"entry_price", "entry_limit", "stop", "target", "levels_status"} <= payload["momentum"][0].keys()
    assert "score" not in payload["momentum"][0]


def test_momentum_levels_follow_direction_and_atr_reference():
    from execution.watchlist_quant import _momentum_signal

    long = _momentum_signal({"price": 100.0, "ma20": 101.0, "ma50": 99.0, "atr14": 4.0})
    short = _momentum_signal({"price": 100.0, "ma20": 99.0, "ma50": 101.0, "atr14": 4.0})
    mixed = _momentum_signal({"price": 100.0, "ma20": 98.0, "ma50": 99.0, "atr14": 4.0})

    assert long["direction"] == "Viés de alta"
    assert long["entry_price"] == 100.0
    assert long["entry_limit"] == 101.0
    assert long["entry_limit_side"] == "Teto"
    assert long["stop"] == 94.0
    assert long["target"] == 112.0
    assert short["direction"] == "Viés de baixa"
    assert short["entry_limit"] == 99.0
    assert short["entry_limit_side"] == "Piso"
    assert short["stop"] == 106.0
    assert short["target"] == 88.0
    assert mixed["entry_price"] is mixed["entry_limit"] is mixed["stop"] is mixed["target"] is None


def test_mean_reversion_does_not_publish_levels_without_confirmation():
    from execution.watchlist_quant import _mean_reversion_signal

    result = _mean_reversion_signal({"z20": 1.8})

    assert result is not None
    assert result["levels_status"] == "Não gerados · desvio sem confirmação direcional"
    assert all(result[key] is None for key in ("entry_price", "entry_limit", "stop", "target"))


def test_volatility_regime_is_explicitly_non_directional():
    from execution.watchlist_quant import _volatility_signal

    result = _volatility_signal({"vol20": 40.0, "vol_ratio": None, "z20": 1.2, "atr14": 2.0})

    assert result is not None
    assert result["regime"] == "Expansao"
    assert result["levels_status"] == "Não aplicável · regime sem direção"
