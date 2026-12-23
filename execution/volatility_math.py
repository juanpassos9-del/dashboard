"""Mathematics for Deribit inverse options and Raw SVI slices."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.optimize import least_squares


def _cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def deribit_inverse_option_price_coin(
    option_type: str,
    spot: float,
    forward: float,
    strike: float,
    volatility: float,
    time_years: float,
) -> float | None:
    """Price a Deribit inverse option in underlying coin units, per official formula."""
    if option_type not in {"call", "put"} or min(spot, forward, strike, volatility, time_years) <= 0:
        return None
    rate = math.log(forward / spot) / time_years
    root_t = math.sqrt(time_years)
    d1 = (math.log(spot / strike) + (rate + volatility * volatility / 2.0) * time_years) / (volatility * root_t)
    d2 = d1 - volatility * root_t
    if option_type == "call":
        return _cdf(d1) - strike / forward * _cdf(d2)
    return strike / forward * _cdf(-d2) - _cdf(-d1)


def implied_volatility_inverse(
    option_type: str,
    premium_coin: float | None,
    spot: float | None,
    forward: float | None,
    strike: float | None,
    time_years: float | None,
    *,
    max_volatility: float = 8.0,
) -> float | None:
    """Invert the inverse-option model with bisection; return decimal IV or None."""
    values = (premium_coin, spot, forward, strike, time_years)
    if any(value is None or not math.isfinite(float(value)) or float(value) <= 0 for value in values):
        return None
    premium = float(premium_coin)
    low, high = 1e-5, max_volatility
    low_price = deribit_inverse_option_price_coin(option_type, float(spot), float(forward), float(strike), low, float(time_years))
    high_price = deribit_inverse_option_price_coin(option_type, float(spot), float(forward), float(strike), high, float(time_years))
    if low_price is None or high_price is None or premium < low_price - 1e-9 or premium > high_price + 1e-9:
        return None
    for _ in range(80):
        mid = (low + high) / 2.0
        price = deribit_inverse_option_price_coin(option_type, float(spot), float(forward), float(strike), mid, float(time_years))
        if price is None:
            return None
        if price < premium:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


def raw_svi_total_variance(k: Any, a: float, b: float, rho: float, m: float, sigma: float) -> np.ndarray:
    k_values = np.asarray(k, dtype=float)
    return a + b * (rho * (k_values - m) + np.sqrt((k_values - m) ** 2 + sigma ** 2))


def validate_raw_svi(params: dict[str, float], k_min: float, k_max: float) -> dict[str, Any]:
    a, b, rho, m, sigma = (params[key] for key in ("a", "b", "rho", "m", "sigma"))
    grid = np.linspace(k_min, k_max, 401)
    x = grid - m
    w = raw_svi_total_variance(grid, a, b, rho, m, sigma)
    w_prime = b * (rho + x / np.sqrt(x * x + sigma * sigma))
    w_second = b * sigma * sigma / np.power(x * x + sigma * sigma, 1.5)
    positive = bool(np.all(w > 0))
    density = ((1 - grid * w_prime / (2 * w)) ** 2
               - (w_prime * w_prime / 4) * (1 / w + 0.25) + w_second / 2) if positive else np.array([-math.inf])
    butterfly_min = float(np.min(density))
    tail_slope_ok = b * (1 + abs(rho)) < 2
    return {
        "positive_total_variance": positive,
        "butterfly_valid_on_tested_domain": bool(tail_slope_ok and butterfly_min >= -1e-7),
        "tail_slope_condition": bool(tail_slope_ok),
        "minimum_density_g": butterfly_min,
        "tested_k_domain": [float(k_min), float(k_max)],
    }


def fit_raw_svi(points: list[dict[str, float]]) -> dict[str, Any]:
    """Robustly fit one expiry slice; the result is not automatically calendar-arbitrage-free."""
    valid = [p for p in points if all(math.isfinite(float(p.get(key, math.nan))) for key in ("k", "iv", "time_years"))
             and p["iv"] > 0 and p["time_years"] > 0]
    grouped: dict[float, list[dict[str, float]]] = {}
    for point in valid:
        grouped.setdefault(round(float(point["k"]), 5), []).append(point)
    if len(grouped) < 8:
        return {"valid": False, "reason": "menos de 8 strikes distintos para calibrar SVI", "point_count": len(grouped)}
    k = np.array(sorted(grouped), dtype=float)
    iv = np.array([float(np.mean([p["iv"] for p in grouped[key]])) for key in k])
    t = float(np.median([p["time_years"] for p in valid]))
    if not math.isfinite(t) or t <= 0:
        return {"valid": False, "reason": "maturidade inválida", "point_count": len(k)}
    target = iv * iv * t
    initial_min = max(1e-6, float(np.min(target)) * 0.5)
    x0 = np.array([math.log(initial_min), 0.12, 0.0, float(np.median(k)), math.log(max(0.04, (k[-1] - k[0]) / 4))])
    lower = np.array([-18.0, 1e-6, -0.98, -4.0, -9.0])
    upper = np.array([3.0, 2.0, 0.98, 4.0, 1.0])

    def decode(params):
        min_variance = math.exp(params[0])
        b, rho, m, sigma = params[1], params[2], params[3], math.exp(params[4])
        a = min_variance - b * sigma * math.sqrt(1 - rho * rho)
        return {"a": a, "b": b, "rho": rho, "m": m, "sigma": sigma}

    def residual(params):
        p = decode(params)
        return raw_svi_total_variance(k, **p) - target

    try:
        result = least_squares(residual, x0, bounds=(lower, upper), loss="soft_l1", f_scale=max(float(np.std(target)) * 0.2, 1e-5), max_nfev=2500)
    except Exception as exc:
        return {"valid": False, "reason": f"otimizador falhou: {type(exc).__name__}", "point_count": len(k)}
    params = decode(result.x)
    validation = validate_raw_svi(params, float(k[0]), float(k[-1]))
    fitted_iv = np.sqrt(np.maximum(raw_svi_total_variance(k, **params), 0) / t)
    rmse_vol_points = float(np.sqrt(np.mean((fitted_iv - iv) ** 2)) * 100)
    accepted = bool(result.success and validation["positive_total_variance"] and validation["butterfly_valid_on_tested_domain"])
    return {
        "valid": accepted,
        "reason": None if accepted else "convergência ou validação butterfly reprovada",
        "parameters": {key: float(value) for key, value in params.items()},
        "time_years": t,
        "point_count": len(k),
        "rmse_iv_points": rmse_vol_points,
        "validation": validation,
        "optimizer_success": bool(result.success),
    }


def validate_calendar(models: list[dict[str, Any]]) -> dict[str, Any]:
    valid = sorted((model for model in models if model.get("valid")), key=lambda model: model["time_years"])
    checked_pairs = 0
    minimum_increment = math.inf
    for shorter, longer in zip(valid, valid[1:]):
        k_min = max(shorter["validation"]["tested_k_domain"][0], longer["validation"]["tested_k_domain"][0])
        k_max = min(shorter["validation"]["tested_k_domain"][1], longer["validation"]["tested_k_domain"][1])
        if k_min >= k_max:
            continue
        grid = np.linspace(k_min, k_max, 101)
        w_short = raw_svi_total_variance(grid, **shorter["parameters"])
        w_long = raw_svi_total_variance(grid, **longer["parameters"])
        minimum_increment = min(minimum_increment, float(np.min(w_long - w_short)))
        checked_pairs += 1
    return {
        "valid": checked_pairs > 0 and minimum_increment >= -1e-7,
        "checked_adjacent_expiry_pairs": checked_pairs,
        "minimum_total_variance_increment": None if math.isinf(minimum_increment) else minimum_increment,
        "scope": "pares adjacentes e domínio k sobreposto; não certifica fora do domínio testado",
    }


def ssvi_total_variance(k: Any, theta: float, rho: float, eta: float, gamma: float) -> np.ndarray:
    k_values = np.asarray(k, dtype=float)
    phi = eta / (theta ** gamma * (1 + theta) ** (1 - gamma))
    return theta / 2 * (1 + rho * phi * k_values + np.sqrt((phi * k_values + rho) ** 2 + 1 - rho * rho))


def fit_ssvi_surface(slices: list[dict[str, Any]]) -> dict[str, Any]:
    """Fit one SSVI parameterization across expiries and numerically validate the observed domain."""
    usable = []
    for slice_data in slices:
        t = float(slice_data.get("time_years") or 0)
        points = [p for p in slice_data.get("points", []) if p.get("iv", 0) > 0]
        atm = [p["iv"] for p in points if abs(float(p["k"])) <= 0.02]
        if t <= 0 or len(points) < 8 or not atm:
            continue
        theta = float(np.mean(atm)) ** 2 * t
        usable.append({"expiration": slice_data.get("expiration"), "time_years": t, "theta": theta, "points": points})
    usable.sort(key=lambda item: item["time_years"])
    point_count = sum(len(item["points"]) for item in usable)
    if len(usable) < 3 or point_count < 30:
        return {"valid": False, "reason": "SSVI requer pelo menos 3 vencimentos, ATM observado e 30 pontos válidos", "slice_count": len(usable), "point_count": point_count}

    theta_steps = np.diff([item["theta"] for item in usable])
    theta_monotonic = bool(np.all(theta_steps >= -1e-8))
    k_values = np.concatenate([[float(point["k"]) for point in item["points"]] for item in usable])
    target = np.concatenate([[float(point["iv"]) ** 2 * item["time_years"] for point in item["points"]] for item in usable])
    theta_by_row = np.concatenate([[item["theta"]] * len(item["points"]) for item in usable])
    x0 = np.array([-0.2, 0.5, 0.5])
    lower, upper = np.array([-0.98, 1e-3, 0.01]), np.array([0.98, 12.0, 0.99])

    def residual(params):
        rho, eta, gamma = params
        return ssvi_total_variance(k_values, theta_by_row, rho, eta, gamma) - target

    # theta is vectorized in the SSVI expression; each observation uses its expiry ATM variance.
    try:
        result = least_squares(residual, x0, bounds=(lower, upper), loss="soft_l1", max_nfev=5000)
    except Exception as exc:
        return {"valid": False, "reason": f"otimizador SSVI falhou: {type(exc).__name__}", "slice_count": len(usable), "point_count": point_count}
    rho, eta, gamma = map(float, result.x)
    all_k_min = max(float(min(p["k"] for p in item["points"])) for item in usable)
    all_k_max = min(float(max(p["k"] for p in item["points"])) for item in usable)
    if all_k_min >= all_k_max:
        return {"valid": False, "reason": "sem domínio de moneyness comum entre vencimentos", "slice_count": len(usable), "point_count": point_count}
    k_grid = np.linspace(all_k_min, all_k_max, 301)
    butterfly_min = math.inf
    calendar_min = math.inf
    positive = True
    prior_w = None
    for item in usable:
        w = ssvi_total_variance(k_grid, item["theta"], rho, eta, gamma)
        positive = positive and bool(np.all(w > 0))
        first = np.gradient(w, k_grid)
        second = np.gradient(first, k_grid)
        density = (1 - k_grid * first / (2 * w)) ** 2 - (first * first / 4) * (1 / w + 0.25) + second / 2
        butterfly_min = min(butterfly_min, float(np.min(density)))
        if prior_w is not None:
            calendar_min = min(calendar_min, float(np.min(w - prior_w)))
        prior_w = w
    calendar_valid = theta_monotonic and calendar_min >= -1e-7
    butterfly_valid = butterfly_min >= -1e-6
    validation = {
        "positive_total_variance": positive,
        "butterfly_valid_on_common_domain": butterfly_valid,
        "calendar_valid_on_common_domain": calendar_valid,
        "atm_total_variance_monotonic": theta_monotonic,
        "minimum_density_g": butterfly_min,
        "minimum_calendar_increment": None if math.isinf(calendar_min) else calendar_min,
        "common_k_domain": [all_k_min, all_k_max],
        "slice_count": len(usable),
    }
    fitted = np.concatenate([
        ssvi_total_variance(np.array([p["k"] for p in item["points"]]), item["theta"], rho, eta, gamma)
        for item in usable
    ])
    rmse = float(np.sqrt(np.mean((fitted - target) ** 2)))
    accepted = bool(result.success and positive and butterfly_valid and calendar_valid)
    return {
        "valid": accepted,
        "reason": None if accepted else "SSVI reprovado em convergência, butterfly ou calendário",
        "parameters": {"rho": rho, "eta": eta, "gamma": gamma},
        "slices": [{"expiration": item["expiration"], "time_years": item["time_years"], "theta": item["theta"]} for item in usable],
        "point_count": point_count,
        "rmse_total_variance": rmse,
        "validation": validation,
        "optimizer_success": bool(result.success),
    }
