import math

import numpy as np

from execution.volatility_math import (
    deribit_inverse_option_price_coin,
    fit_raw_svi,
    implied_volatility_inverse,
    raw_svi_total_variance,
    fit_ssvi_surface,
    ssvi_total_variance,
    validate_calendar,
)


def test_deribit_inverse_model_round_trips_coin_premium_to_iv():
    for option_type in ("call", "put"):
        price = deribit_inverse_option_price_coin(option_type, 100_000, 101_000, 100_000, 0.72, 4 / 365)
        iv = implied_volatility_inverse(option_type, price, 100_000, 101_000, 100_000, 4 / 365)
        assert iv == pytest.approx(0.72, rel=1e-6)


def test_inverse_iv_rejects_premium_outside_model_bounds():
    assert implied_volatility_inverse("call", 1.5, 100_000, 100_000, 100_000, 1 / 365) is None


def test_raw_svi_recovers_a_smooth_slice_and_passes_butterfly_check():
    expected = {"a": 0.01, "b": 0.12, "rho": -0.25, "m": 0.01, "sigma": 0.22}
    k = np.linspace(-0.35, 0.35, 25)
    t = 14 / 365
    iv = np.sqrt(raw_svi_total_variance(k, **expected) / t)
    result = fit_raw_svi([{"k": float(x), "iv": float(vol), "time_years": t} for x, vol in zip(k, iv)])
    assert result["valid"] is True
    assert result["rmse_iv_points"] < 0.01
    assert result["validation"]["butterfly_valid_on_tested_domain"] is True


def test_calendar_validation_is_explicit_about_unchecked_pairs():
    model = {"valid": True, "time_years": 1 / 365, "parameters": {"a": 0.01, "b": 0.1, "rho": 0.0, "m": 0.0, "sigma": 0.2},
             "validation": {"tested_k_domain": [-0.2, 0.2]}}
    result = validate_calendar([model])
    assert result["valid"] is False
    assert result["checked_adjacent_expiry_pairs"] == 0


def test_ssvi_recovers_joint_surface_and_checks_butterfly_calendar():
    rho, eta, gamma = -0.20, 0.75, 0.50
    slices = []
    for expiry, time_years, theta in (("a", 0.03, 0.02), ("b", 0.08, 0.04), ("c", 0.16, 0.07)):
        k_values = np.linspace(-0.24, 0.24, 13)
        variance = ssvi_total_variance(k_values, theta, rho, eta, gamma)
        points = [{"k": float(k), "iv": float(math.sqrt(w / time_years))} for k, w in zip(k_values, variance)]
        slices.append({"expiration": expiry, "time_years": time_years, "points": points})
    fit = fit_ssvi_surface(slices)
    assert fit["valid"] is True
    assert fit["validation"]["butterfly_valid_on_common_domain"] is True
    assert fit["validation"]["calendar_valid_on_common_domain"] is True


import pytest
