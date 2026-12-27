from datetime import date

import pytest

from execution.di_curve_visualization import _hollow_ring_mesh, build_di_stacked_ring_figure, summarize_di_curve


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
    contracts = [
        _contract("DI1F27", "2027-01-01", 14.4),
        _contract("DI1F28", "2028-01-01", 13.8),
    ]
    result = summarize_di_curve(contracts, as_of=AS_OF)
    figure = build_di_stacked_ring_figure(contracts, as_of=AS_OF)
    meshes = [trace for trace in figure.data if trace.type == "mesh3d"]

    assert result["shape"] == "Curva invertida"
    assert result["spread_pp"] == pytest.approx(-0.6)
    assert [sum(mesh.z) / len(mesh.z) for mesh in meshes] == pytest.approx([14.4, 13.8])


def test_di_stacked_ring_figure_is_hollow_and_curve_height_tracks_rate():
    contracts = [
        _contract("DI1F27", "2027-01-01", 13.5),
        _contract("DI1F28", "2028-01-01", 14.1),
        _contract("DI1F29", "2029-01-01", 14.5),
    ]

    figure = build_di_stacked_ring_figure(contracts, as_of=AS_OF)

    meshes = [trace for trace in figure.data if trace.type == "mesh3d"]
    outlines = [trace for trace in figure.data if trace.name and trace.name.startswith("Anel completo")]
    curve = next(trace for trace in figure.data if trace.name == "Curva DI · vencimentos observados")
    centers = next(trace for trace in figure.data if trace.type == "scatter3d" and trace.mode == "markers+text")
    assert len(meshes) == 3
    assert len(outlines) == 3
    assert all(outline.x[0] == pytest.approx(outline.x[-1]) and outline.y[0] == pytest.approx(outline.y[-1]) for outline in outlines)
    assert [sum(mesh.z) / len(mesh.z) for mesh in meshes] == pytest.approx([13.5, 14.1, 14.5])
    assert list(curve.x) == sorted(curve.x)
    assert curve.z[0] < curve.z[1] < curve.z[2]
    assert list(centers.customdata[0][:2]) == ["DI1F27", "2027-01-01"]
    assert centers.customdata[0][6] == "13.500"
    assert figure.layout.scene.xaxis.title.text.startswith("Prazo")
    assert figure.layout.scene.zaxis.title.text.startswith("Taxa DI")
    assert all((x * x + y * y) > 0.0001 for x, y in zip(meshes[0].x, meshes[0].y))
    assert figure.layout.scene.xaxis.range[0] < 0 < figure.layout.scene.xaxis.range[1]


def test_di_ring_colors_distinguish_tenor_groups_and_vary_within_group():
    contracts = [
        _contract("DI1F27A", "2027-03-01", 13.5),
        _contract("DI1F27B", "2027-11-01", 13.7),
        _contract("DI1F28", "2028-06-01", 13.9),
        _contract("DI1F29", "2029-06-01", 14.1),
        _contract("DI1F31", "2031-06-01", 14.3),
    ]

    figure = build_di_stacked_ring_figure(contracts, as_of=AS_OF)
    ring_colors = [trace.color for trace in figure.data if trace.type == "mesh3d"]

    assert len(set(ring_colors)) == len(contracts)
    assert len([trace for trace in figure.data if trace.name and trace.name.startswith("Curto")]) == 1
    assert len([trace for trace in figure.data if trace.name and trace.name.startswith("Médio")]) == 1
    assert len([trace for trace in figure.data if trace.name and trace.name.startswith("Longo")]) == 1


def test_di_hollow_rings_have_thin_tubes_to_keep_close_tenors_visible():
    _, _, _, _, _, _, tube_radius, vertical_radius = _hollow_ring_mesh(14.0, 1.0)

    assert tube_radius == pytest.approx(0.025)
    assert vertical_radius == pytest.approx(0.0125)

