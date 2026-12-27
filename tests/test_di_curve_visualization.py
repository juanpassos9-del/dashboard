from datetime import date

import pytest

from execution.di_curve_visualization import build_di_stacked_disc_figure, summarize_di_curve


AS_OF = date(2026, 12, 27)


def _contract(symbol, maturity, rate, status="fresh"):
    return {
        "symbol": symbol,
        "maturity_date": maturity,
        "rate": rate,
        "market_status": status,
        "market_age_seconds": 15 if status == "fresh" else 2400 if status == "stale" else None,
        "source": "Infomoney",
    }


def test_di_curve_summary_interprets_fresh_endpoints_and_counts_data_quality():
    result = summarize_di_curve([
        _contract("DI1F27", "2027-01-01", 13.5),
        _contract("DI1F28", "2028-01-01", 14.1),
        _contract("DI1F29", "2029-01-01", 14.5, "stale"),
        _contract("DI1F26", "2026-01-01", 15.0),
    ], as_of=AS_OF)

    assert result["count"] == 3
    assert result["fresh_count"] == 2
    assert result["stale_count"] == 1
    assert result["spread_pp"] == pytest.approx(0.6)
    assert result["shape"] == "Curva ascendente"
    assert result["short"]["symbol"] == "DI1F27"
    assert result["long"]["symbol"] == "DI1F28"


def test_di_curve_summary_does_not_classify_from_stale_or_unknown_quotes():
    result = summarize_di_curve([
        _contract("DI1F27", "2027-01-01", 14.0, "stale"),
        _contract("DI1F28", "2028-01-01", 13.0, "unknown"),
    ], as_of=AS_OF)

    assert result["spread_pp"] is None
    assert result["shape"] == "Dados frescos insuficientes para interpretar a inclinação"
    assert result["short"] is None
    assert result["long"] is None


def test_di_curve_summary_flags_inversion_from_fresh_long_end_below_short_end():
    result = summarize_di_curve([
        _contract("DI1F27", "2027-01-01", 14.4),
        _contract("DI1F28", "2028-01-01", 13.8),
    ], as_of=AS_OF)

    assert result["shape"] == "Curva invertida"
    assert result["spread_pp"] == pytest.approx(-0.6)


def test_di_stacked_disc_figure_has_actual_centers_and_a_3d_curve():
    contracts = [
        _contract("DI1F27", "2027-01-01", 13.5),
        _contract("DI1F28", "2028-01-01", 14.1),
        _contract("DI1F29", "2029-01-01", 14.5),
    ]

    figure = build_di_stacked_disc_figure(contracts, as_of=AS_OF)

    meshes = [trace for trace in figure.data if trace.type == "mesh3d"]
    curve = next(trace for trace in figure.data if trace.name == "Curva DI · centros observados")
    centers = next(trace for trace in figure.data if trace.type == "scatter3d" and trace.mode == "markers+text")
    assert len(meshes) == 3
    assert list(curve.x) == [13.5, 14.1, 14.5]
    assert len(curve.z) == 3
    assert list(centers.customdata[0][:2]) == ["DI1F27", "2027-01-01"]
    assert figure.layout.scene.xaxis.title.text.startswith("Taxa DI")
    assert figure.layout.scene.zaxis.title.text.startswith("Prazo")

