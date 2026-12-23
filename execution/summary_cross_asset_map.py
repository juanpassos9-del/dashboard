"""Cross-asset summary map built only from already available dashboard quotes."""

from __future__ import annotations

import math
from statistics import median
from typing import Any, Iterable, Mapping
import unicodedata


_CLASS_LANE_COLORS = (
    "#176079", "#2A557A", "#4A4778", "#684760",
    "#70572B", "#28634F", "#6A4148", "#405B70",
)


def build_cross_asset_rows(
    changes: Mapping[str, Mapping[str, Any]],
    class_lanes: Iterable[tuple[str, Iterable[str]]],
) -> list[dict[str, Any]]:
    """Normalize each asset against the typical absolute move of its own class."""
    rows: list[dict[str, Any]] = []
    for class_name, keys in class_lanes:
        pending = []
        for key in keys:
            item = changes.get(key) or {}
            try:
                raw_value = item.get("delta") * 100 if item.get("kind") == "yield" and item.get("delta") is not None else item.get("pct")
                value = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value):
                continue
            pending.append((key, item, value))

        if not pending:
            continue
        class_floor = {
            "Cripto": 2.0,
            "Tecnologia": 1.0,
            "Índices": 0.5,
            "FX": 0.25,
            "Brasil": 0.6,
            "Commodities": 0.6,
            "Volatilidade": 3.0,
        }
        normalized_class = unicodedata.normalize("NFKD", class_name).encode("ascii", "ignore").decode().casefold()
        normalized_floors = {
            unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold(): value
            for name, value in class_floor.items()
        }
        floor = 1.0 if any(item.get("kind") == "yield" for _, item, _ in pending) else normalized_floors.get(normalized_class, 0.5)
        typical_move = (
            floor
            if len(pending) == 1
            else max(median(abs(value) for _, _, value in pending), floor)
        )
        for key, item, value in pending:
            score = max(-3.0, min(3.0, value / typical_move))
            is_yield = item.get("kind") == "yield"
            current = item.get("price")
            reference = item.get("reference")
            rows.append({
                "key": key,
                "label": str(item.get("label") or key),
                "class": class_name,
                "movement": value,
                "unit": "bps" if is_yield else "%",
                "score": score,
                "current": f"{current:.3f}%" if is_yield and current is not None else f"{current:,.4f}" if current is not None and current < 100 else f"{current:,.2f}" if current is not None else "indisponível",
                "reference": f"{reference:.3f}%" if is_yield and reference is not None else f"{reference:,.4f}" if reference is not None and reference < 100 else f"{reference:,.2f}" if reference is not None else "indisponível",
                "basis": str(item.get("basis") or "referência indisponível"),
                "source": str(item.get("source") or "Fonte indisponível"),
                "age": str(item.get("age_label") or "idade n/d"),
                "freshness": str(item.get("freshness") or "unknown"),
                "market_type": str(item.get("market_type") or "tipo não informado"),
                "instrument": str(item.get("instrument") or key),
                "mapping_note": str(item.get("mapping_note") or ""),
            })
    return rows


def build_cross_asset_figure(
    rows: Iterable[Mapping[str, Any]],
    selected_class: str = "Todas",
):
    """Create a 3D lane chart; the existing 2D cross-asset chart remains separate."""
    import plotly.graph_objects as go

    selected = [row for row in rows if selected_class == "Todas" or row.get("class") == selected_class]
    classes = list(dict.fromkeys(str(row["class"]) for row in selected))
    class_positions = {name: index for index, name in enumerate(classes)}
    positions: dict[int, float] = {}
    for class_name in classes:
        members = [row for row in selected if row["class"] == class_name]
        center = (len(members) - 1) / 2
        for index, row in enumerate(members):
            positions[id(row)] = index - center

    x_min = min(positions.values(), default=-1.0) - 0.65
    x_max = max(positions.values(), default=1.0) + 0.65
    if x_max - x_min < 3:
        x_min, x_max = -1.5, 1.5
    traces = []
    for lane_index, _ in enumerate(classes):
        traces.append(go.Mesh3d(
            x=[x_min, x_max, x_max, x_min],
            y=[lane_index - 0.43, lane_index - 0.43, lane_index + 0.43, lane_index + 0.43],
            z=[-3.31, -3.31, -3.31, -3.31],
            i=[0, 0], j=[1, 2], k=[2, 3],
            color=_CLASS_LANE_COLORS[lane_index % len(_CLASS_LANE_COLORS)],
            opacity=0.72,
            hoverinfo="skip",
            showlegend=False,
            lighting={"ambient": 1, "diffuse": 0, "specular": 0},
        ))

    for direction, color, name in (
        ("alta", "#36D99A", "Alta"),
        ("queda", "#F06470", "Queda"),
        ("neutro", "#8997A8", "Sem variação"),
    ):
        lane_x, lane_y, lane_z = [], [], []
        marker_x, marker_y, marker_z, labels, custom = [], [], [], [], []
        for row in selected:
            score = float(row["score"])
            if (
                direction == "alta" and score <= 0
                or direction == "queda" and score >= 0
                or direction == "neutro" and score != 0
            ):
                continue
            x = positions[id(row)]
            y = class_positions[str(row["class"])]
            if score != 0:
                lane_x.extend((x, x, None))
                lane_y.extend((y, y, None))
                lane_z.extend((0, score, None))
            marker_x.append(x)
            marker_y.append(y)
            marker_z.append(score)
            movement_label = f"{row['movement']:+.2f}%" if row["unit"] == "%" else f"{row['movement']:+.1f} bps"
            labels.append(f"{row['key']} {movement_label}")
            custom.append([
                row["label"], row["movement"], row["unit"], row["current"], row["reference"],
                row["basis"], row["source"], row["age"], row["freshness"], row["market_type"],
                row["instrument"], row["mapping_note"],
            ])
        if marker_x:
            traces.append(go.Scatter3d(
                x=lane_x, y=lane_y, z=lane_z, mode="lines",
                line={"color": color, "width": 3}, hoverinfo="skip", showlegend=False,
            ))
            traces.append(go.Scatter3d(
                x=marker_x, y=marker_y, z=marker_z, mode="markers+text",
                name=name, text=labels, textposition="top center",
                textfont={"size": 8, "color": "#E8EEF5"},
                marker={"size": 6, "color": color, "line": {"color": "#111923", "width": 1}},
                customdata=custom,
                hovertemplate=(
                    "<b>%{customdata[0]}</b> · %{customdata[9]}"
                    "<br>Movimento: %{customdata[1]:+.3f} %{customdata[2]}"
                    "<br>Atual: %{customdata[3]} · referência: %{customdata[4]}"
                    "<br>Base: %{customdata[5]}"
                    "<br>Fonte: %{customdata[6]} · idade: %{customdata[7]}"
                    "<br>Estado: %{customdata[8]} · instrumento: %{customdata[10]}"
                    "<br>%{customdata[11]}<extra></extra>"
                ),
            ))

    fig = go.Figure(data=traces)
    fig.update_layout(
        template="plotly_dark",
        height=560,
        margin={"l": 0, "r": 0, "t": 20, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0d1219",
        hoverlabel={"bgcolor": "#111923", "font_size": 12},
        legend={"orientation": "h", "y": 1.02, "x": 0.02},
        scene={
            "bgcolor": "rgba(0,0,0,0)",
            "xaxis": {"title": "Ativos na classe", "range": [x_min, x_max], "showticklabels": False, "showbackground": True, "backgroundcolor": "#101720", "gridcolor": "#26313e", "zerolinecolor": "#526174"},
            "yaxis": {"title": {"text": "Classe", "font": {"color": "#E8EEF5", "size": 13}}, "tickfont": {"color": "#F4F7FB", "size": 12}, "tickmode": "array", "tickvals": list(range(len(classes))), "ticktext": classes, "showbackground": True, "backgroundcolor": "#0d1219", "gridcolor": "#26313e", "zerolinecolor": "#526174"},
            "zaxis": {"title": "Movimento relativo à classe", "range": [-3.35, 3.35], "tickvals": [-3, -2, -1, 0, 1, 2, 3], "ticktext": ["-3×", "-2×", "-1×", "0", "+1×", "+2×", "+3×"], "showbackground": True, "backgroundcolor": "#101720", "gridcolor": "#26313e", "zerolinecolor": "#728096"},
            "camera": {"eye": {"x": 1.65, "y": 1.65, "z": 1.15}},
            "aspectmode": "manual",
            "aspectratio": {"x": 1.7, "y": 1.25, "z": 0.9},
        },
        uirevision="resumo-cross-asset-map",
    )
    return fig
