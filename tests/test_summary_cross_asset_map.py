from execution.summary_cross_asset_map import build_cross_asset_figure, build_cross_asset_rows


def test_cross_asset_rows_normalize_within_class_and_keep_quote_context():
    changes = {
        "A": {"label": "Asset A", "kind": "price", "pct": 1.0, "price": 101, "reference": 100, "basis": "24h", "source": "WS", "age_label": "2s", "freshness": "fresh"},
        "B": {"label": "Asset B", "kind": "price", "pct": -2.0, "price": 98, "reference": 100, "basis": "24h", "source": "WS", "age_label": "3s", "freshness": "fresh"},
        "Y2": {"label": "Treasury 2Y", "kind": "yield", "delta": 0.02, "price": 4.52, "reference": 4.50},
        "Y10": {"label": "Treasury 10Y", "kind": "yield", "delta": -0.04, "price": 4.46, "reference": 4.50},
    }

    rows = build_cross_asset_rows(changes, (("Índices", ("A", "B")), ("Treasuries", ("Y2", "Y10"))))

    assert [row["score"] for row in rows[:2]] == [2 / 3, -4 / 3]
    assert [row["score"] for row in rows[2:]] == [2 / 3, -4 / 3]
    assert rows[0]["movement"] == 1.0
    assert rows[0]["unit"] == "%"
    assert rows[2]["movement"] == 2.0
    assert rows[2]["unit"] == "bps"


def test_cross_asset_rows_skip_missing_or_non_finite_moves():
    changes = {
        "A": {"kind": "price", "pct": None},
        "B": {"kind": "price", "pct": float("nan")},
        "C": {"kind": "price", "pct": 0.0, "price": 100, "reference": 100},
    }

    rows = build_cross_asset_rows(changes, (("Índices", ("A", "B", "C")),))

    assert [row["key"] for row in rows] == ["C"]
    assert rows[0]["score"] == 0


def test_single_asset_class_uses_class_scale_floor_instead_of_always_scoring_one():
    rows = build_cross_asset_rows(
        {"SPX": {"kind": "price", "pct": 1.0, "price": 5050, "reference": 5000}},
        (("Índices", ("SPX",)),),
    )

    assert rows[0]["score"] == 2.0


def test_cross_asset_figure_is_interactive_and_class_filterable():
    rows = build_cross_asset_rows(
        {
            "BTC": {"label": "Bitcoin", "kind": "crypto", "pct": 2.0, "price": 50000, "reference": 49000},
            "SPX": {"label": "S&P 500", "kind": "price", "pct": -1.0, "price": 5000, "reference": 5050},
        },
        (("Cripto", ("BTC",)), ("Índices", ("SPX",))),
    )

    fig = build_cross_asset_figure(rows, "Cripto")

    assert fig.layout.scene.yaxis.ticktext == ("Cripto",)
    assert fig.layout.uirevision == "resumo-cross-asset-map"
    assert any("Bitcoin" in str(trace.customdata) for trace in fig.data if trace.customdata is not None)
    assert any("BTC +2.00%" in text for trace in fig.data for text in (trace.text or ()))
    assert sum(trace.type == "mesh3d" for trace in fig.data) == 1
    lane = next(trace for trace in fig.data if trace.type == "mesh3d")
    assert lane.opacity >= 0.7
    assert fig.layout.scene.yaxis.tickfont.color == "#F4F7FB"


def test_cross_asset_figure_keeps_treasury_change_in_basis_points_on_visible_label():
    rows = build_cross_asset_rows(
        {"US10Y": {"label": "Treasury 10Y", "kind": "yield", "delta": 0.015, "price": 4.50, "reference": 4.485}},
        (("Treasuries", ("US10Y",)),),
    )

    fig = build_cross_asset_figure(rows)

    assert any("US10Y +1.5 bps" in text for trace in fig.data for text in (trace.text or ()))
