from execution.volatility_page import _surface_thermometer_figure, build_observed_surface, compare_surface_snapshots


def _quote(expiration, dte, k, option_type, iv):
    return {
        "instrument_name": f"OPT-{expiration}-{k}-{option_type}",
        "expiration": expiration,
        "days_to_expiration": dte,
        "strike": 100 * (2.718281828 ** k),
        "underlying_price": 100,
        "option_type": option_type,
        "mark_iv": iv,
        "data_age_seconds": 2,
        "bid_price": 1,
        "ask_price": 1.2,
    }


def test_surface_uses_fresh_otm_quotes_and_does_not_extrapolate():
    quotes = [
        _quote("exp1", 1, -0.10, "put", 0.72),
        _quote("exp1", 1, 0.00, "call", 0.65),
        _quote("exp1", 1, 0.10, "call", 0.70),
        _quote("exp2", 7, -0.03, "put", 0.61),
        _quote("exp2", 7, 0.10, "call", 0.59),
        _quote("exp2", 7, 0.20, "call", 0.66),
        _quote("exp2", 7, -0.20, "put", 0.90),
    ]
    quotes[-1]["data_age_seconds"] = 120
    surface = build_observed_surface(quotes)
    assert surface["ready"] is True
    assert surface["expiry_count"] == 2
    assert surface["observed_count"] == 6
    assert any(value != value for value in surface["z"][1])


def test_surface_requires_two_expiries_with_sufficient_strikes():
    quotes = [
        _quote("exp1", 1, -0.10, "put", 0.72),
        _quote("exp1", 1, 0.00, "call", 0.65),
        _quote("exp1", 1, 0.10, "call", 0.70),
    ]
    result = build_observed_surface(quotes)
    assert result["ready"] is False
    assert "dois vencimentos" in result["reason"]


def test_surface_comparison_only_uses_common_maturities_and_moneyness():
    current = {"x": [-0.1, 0, 0.1], "y": [1.01, 7.02], "z": [[60, 62, 64], [55, 57, 59]]}
    previous = {"x": [-0.08, 0.02, 0.12], "y": [1.0, 14.0], "z": [[59, 60, 62], [51, 53, 55]]}
    delta = compare_surface_snapshots(current, previous)
    assert delta is not None
    assert len(delta["y"]) == 1
    assert all(value >= 0 for value in delta["z"][0] if value == value)


def test_surface_comparison_returns_none_without_overlapping_moneyness():
    current = {"x": [-0.1, -0.05, 0], "y": [1], "z": [[60, 62, 64]]}
    previous = {"x": [0.1, 0.15, 0.2], "y": [1], "z": [[60, 62, 64]]}
    assert compare_surface_snapshots(current, previous) is None


def test_surface_thermometer_figure_shows_current_pair_in_four_quadrants():
    figure = _surface_thermometer_figure({
        "price_change_pct": -1.2,
        "iv_change": {"median_pp": 2.5},
    })
    assert len(figure.layout.shapes) == 4
    assert list(figure.data[0].x) == [-1.2]
    assert list(figure.data[0].y) == [2.5]
    assert figure.layout.xaxis.title.text == "Variação do preço (%)"
    assert figure.layout.yaxis.title.text == "Variação mediana da IV (p.p.)"
