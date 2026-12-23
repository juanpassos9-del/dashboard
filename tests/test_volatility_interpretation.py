from datetime import datetime, timezone

import numpy as np

from execution.volatility_interpretation import (
    _atm_iv_at_dte,
    build_decision_context,
    build_surface_thermometer,
    build_volatility_interpretation,
    summarize_index_history,
    summarize_surface_change,
)


def _inputs():
    return {
        "asset": "BTC",
        "quality": {"normalized_quotes": 100, "fresh_quotes": 90},
        "surface": {"ready": True, "observed_count": 120, "expiry_count": 5},
        "skew_rows": [
            {"DTE": 1, "ATM IV %": 68.0, "RR 25D p.p.": -4.0, "BF 25D p.p.": 2.1, "Forward variance status": "sem par anterior"},
            {"DTE": 30, "ATM IV %": 55.0, "RR 25D p.p.": -2.0, "BF 25D p.p.": 1.0, "Forward variance status": "calculada"},
        ],
        "selected_model": "SSVI",
        "model_diagnostics": {"valid": True},
    }


def test_interpretation_describes_structure_without_directional_signal():
    result = build_volatility_interpretation(**_inputs())
    assert result["status"] == "LEITURA DISPONÍVEL"
    assert "concentração relativa" in result["sections"][0]["text"]
    assert "puts" in result["sections"][1]["text"]
    assert "não é previsão direcional" in result["disclaimer"]


def test_interpretation_withholds_strong_summary_when_freshness_is_poor():
    inputs = _inputs()
    inputs["quality"] = {"normalized_quotes": 100, "fresh_quotes": 10}
    result = build_volatility_interpretation(**inputs)
    assert result["status"] == "COBERTURA LIMITADA"
    assert any("timestamp recente" in reason for reason in result["limitations"])


def test_surface_change_summary_reports_regions_only_with_enough_cells():
    change = summarize_surface_change({
        "x": [-0.2, -0.1, 0, 0.1, 0.2],
        "z": [[1, 0.5, 0.2, -0.1, -0.2], [0.8, 0.4, 0.1, -0.2, -0.3], [0.9, 0.5, 0.2, -0.1, -0.2]],
    })
    assert change is not None
    assert change["put_wing_pp"] > 0
    assert change["call_wing_pp"] < 0
    assert change["matched_cells"] == 15


def test_surface_change_summary_rejects_sparse_comparison():
    assert summarize_surface_change({"x": [0, 1], "z": [[1, float("nan")]]}) is None


def _index_points(hours=744):
    start = 1_700_000_000_000
    points = []
    for index in range(hours):
        timestamp = start + index * 3_600_000
        price = 100 * np.exp(0.001 * np.sin(index / 5) + index * 0.00002)
        points.append([timestamp, price])
    captured_at = datetime.fromtimestamp((points[-1][0] + 900_000) / 1000, timezone.utc).isoformat()
    return points, captured_at


def test_index_history_calculates_annualized_realized_vol_for_contiguous_windows():
    points, captured_at = _index_points()
    result = summarize_index_history(points, captured_at)
    assert result["status"] == "OK"
    assert result["realized_vol"]["7D"]["observations"] == 168
    assert result["realized_vol"]["30D"]["observations"] == 720
    assert result["realized_vol"]["30D"]["annualized_pct"] > 0
    assert "1D" in result["returns"]


def test_index_history_does_not_fill_a_gap_in_the_30_day_window():
    points, captured_at = _index_points()
    del points[100]
    result = summarize_index_history(points, captured_at)
    assert "1D" in result["realized_vol"]
    assert "7D" in result["realized_vol"]
    assert "30D" not in result["realized_vol"]


def test_atm_iv_interpolation_is_limited_to_observed_maturities():
    rows = [{"DTE": 5.0, "ATM IV %": 60.0}, {"DTE": 35.0, "ATM IV %": 45.0}]
    assert _atm_iv_at_dte(rows, 20) == 52.5
    assert _atm_iv_at_dte(rows, 2) is None


def test_decision_context_keeps_price_direction_separate_from_volatility_hypothesis():
    context = build_decision_context(
        skew_rows=[{"DTE": 7, "ATM IV %": 40, "RR 25D p.p.": -3.0},
                   {"DTE": 30, "ATM IV %": 45, "RR 25D p.p.": -2.0}],
        market_history={
            "status": "OK",
            "returns": {"1D": 2.0, "7D": 4.0},
            "realized_vol": {"7D": {"annualized_pct": 50}, "30D": {"annualized_pct": 55}},
        },
        deformation=None,
        coverage_complete=True,
    )
    assert context["price_label"] == "ALTA OBSERVADA · 24H E 7D"
    assert context["volatility_label"] == "INVESTIGAR VOL COMPRADA"
    assert context["skew_label"].startswith("PUTS MAIS CARAS")


def test_decision_context_withholds_buy_or_sell_hypothesis_when_horizons_disagree():
    context = build_decision_context(
        skew_rows=[{"DTE": 7, "ATM IV %": 40}, {"DTE": 30, "ATM IV %": 45}],
        market_history={
            "status": "OK",
            "returns": {"1D": -1.0, "7D": 2.0},
            "realized_vol": {"7D": {"annualized_pct": 50}, "30D": {"annualized_pct": 40}},
        },
        deformation=None,
        coverage_complete=True,
    )
    assert context["volatility_label"] == "LEITURA MISTA"
    assert context["price_label"] == "MOVIMENTO MISTO · 24H VS 7D"


def test_decision_context_requires_complete_surface_coverage():
    context = build_decision_context(
        skew_rows=[{"DTE": 7, "ATM IV %": 40}, {"DTE": 30, "ATM IV %": 45}],
        market_history={
            "status": "OK",
            "returns": {"1D": -1.0, "7D": -2.0},
            "realized_vol": {"7D": {"annualized_pct": 50}, "30D": {"annualized_pct": 60}},
        },
        deformation=None,
        coverage_complete=False,
    )
    assert context["volatility_label"] == "SEM CONCLUSÃO"


def test_stale_index_history_withholds_relative_volatility_hypothesis():
    points, captured_at = _index_points()
    stale_at = datetime.fromisoformat(captured_at).timestamp() + 3 * 3600
    stale_capture = datetime.fromtimestamp(stale_at, timezone.utc).isoformat()
    history = summarize_index_history(points, stale_capture)
    assert history["status"] == "STALE"
    context = build_decision_context(
        skew_rows=[{"DTE": 7, "ATM IV %": 40}, {"DTE": 30, "ATM IV %": 45}],
        market_history=history,
        deformation=None,
        coverage_complete=True,
    )
    assert context["volatility_label"] == "SEM CONCLUSÃO"


def test_surface_thermometer_pairs_price_iv_and_skew_changes():
    result = build_surface_thermometer(
        current_price=101,
        current_captured_at="2026-01-01T10:05:00+00:00",
        current_analytics=[{"vencimento": "expiry-1", "RR 25D p.p.": -1.5}],
        prior_snapshot={
            "captured_at": "2026-01-01T10:00:00+00:00",
            "underlying_price": 100,
            "analytics": [{"vencimento": "expiry-1", "RR 25D p.p.": -2.0}],
        },
        deformation={
            "x": [-0.2, -0.1, 0, 0.1, 0.2],
            "z": [[0.5] * 5, [0.4] * 5, [0.6] * 5],
        },
    )
    assert result["status"] == "READY"
    assert result["label"] == "PREÇO SUBIU · IV EXPANDIU"
    assert abs(result["price_change_pct"] - 1) < 1e-9
    assert result["iv_change"]["atm_pp"] == 0.5
    assert result["rr25_change_pp"] == 0.5
    assert result["elapsed_seconds"] == 300


def test_surface_thermometer_waits_for_comparable_capture():
    waiting = build_surface_thermometer(
        current_price=100,
        current_captured_at="2026-01-01T10:00:00+00:00",
        current_analytics=[],
        prior_snapshot=None,
        deformation=None,
    )
    assert waiting["status"] == "WAITING"

    incomplete = build_surface_thermometer(
        current_price=100,
        current_captured_at="2026-01-01T10:05:00+00:00",
        current_analytics=[],
        prior_snapshot={"underlying_price": 100, "captured_at": "2026-01-01T10:00:00+00:00"},
        deformation=None,
    )
    assert incomplete["status"] == "INCOMPLETE"


def test_surface_thermometer_maps_all_price_and_iv_quadrants():
    cases = [
        (101, 0.5, "PREÇO SUBIU · IV EXPANDIU"),
        (101, -0.5, "PREÇO SUBIU · IV COMPRIMIU"),
        (99, 0.5, "PREÇO CAIU · IV EXPANDIU"),
        (99, -0.5, "PREÇO CAIU · IV COMPRIMIU"),
    ]
    deformation = {"x": [-0.2, -0.1, 0, 0.1, 0.2], "z": [[0.5] * 5, [0.4] * 5, [0.6] * 5]}
    for current_price, delta, expected in cases:
        result = build_surface_thermometer(
            current_price=current_price,
            current_captured_at="2026-01-01T10:05:00+00:00",
            current_analytics=[],
            prior_snapshot={"captured_at": "2026-01-01T10:00:00+00:00", "underlying_price": 100},
            deformation={**deformation, "z": [[delta] * 5, [delta] * 5, [delta] * 5]},
        )
        assert result["label"] == expected
