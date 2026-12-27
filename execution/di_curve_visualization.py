"""3D stacked-disc visualization and plain-language summary for DI futures."""

from __future__ import annotations

from datetime import date, datetime
import math
from typing import Any
from zoneinfo import ZoneInfo


_STATUS_COLORS = {
    "fresh": "#20cfb3",
    "stale": "#e6a84b",
    "unknown": "#8995a3",
}
_TENOR_PALETTES = {
    "short": ("Curto · até 1 ano", "#83f2e4", "#008f88", 0.0, 1.0),
    "medium": ("Médio · 1–3 anos", "#ffd37a", "#b87310", 1.0, 3.0),
    "long": ("Longo · acima de 3 anos", "#ffaba1", "#c13e60", 3.0, None),
}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _blend_color(start: str, end: str, fraction: float) -> str:
    amount = max(0.0, min(1.0, fraction))
    start_rgb = tuple(int(start[index:index + 2], 16) for index in (1, 3, 5))
    end_rgb = tuple(int(end[index:index + 2], 16) for index in (1, 3, 5))
    channels = tuple(round(left + (right - left) * amount) for left, right in zip(start_rgb, end_rgb))
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def _tenor_color(tenor_years: float, max_tenor: float) -> tuple[str, str, str]:
    if tenor_years <= 1.0:
        palette = _TENOR_PALETTES["short"]
    elif tenor_years <= 3.0:
        palette = _TENOR_PALETTES["medium"]
    else:
        palette = _TENOR_PALETTES["long"]
    label, start, end, lower, configured_upper = palette
    upper = configured_upper if configured_upper is not None else max(max_tenor, lower + 0.25)
    fraction = (tenor_years - lower) / max(upper - lower, 0.25)
    return label, _blend_color(start, end, fraction), _blend_color(start, end, 0.45)


def _prepared_contracts(contracts: list[dict[str, Any]], as_of: date) -> list[dict[str, Any]]:
    prepared = []
    for row in contracts or []:
        rate = _number(row.get("rate", row.get("price")))
        maturity_text = row.get("maturity_date")
        try:
            maturity = date.fromisoformat(str(maturity_text)) if maturity_text else None
        except ValueError:
            maturity = None
        if rate is None or maturity is None or maturity < as_of:
            continue
        item = dict(row)
        item["rate"] = rate
        item["maturity_date"] = maturity.isoformat()
        item["tenor_years"] = max((maturity - as_of).days / 365.25, 0.0)
        item["market_status"] = str(row.get("market_status") or "unknown").lower()
        if item["market_status"] not in _STATUS_COLORS:
            item["market_status"] = "unknown"
        prepared.append(item)
    return sorted(prepared, key=lambda item: (item["maturity_date"], str(item.get("symbol") or "")))


def summarize_di_curve(contracts: list[dict[str, Any]], *, as_of: date | None = None) -> dict[str, Any]:
    """Summarize only fresh endpoint quotes; retain all valid contracts for the chart."""
    as_of = as_of or datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    rows = _prepared_contracts(contracts, as_of)
    fresh = [row for row in rows if row["market_status"] == "fresh"]
    spread = fresh[-1]["rate"] - fresh[0]["rate"] if len(fresh) >= 2 else None
    if spread is None:
        shape = "Dados frescos insuficientes para interpretar a inclinação"
    elif spread > 0.15:
        shape = "Curva ascendente"
    elif spread < -0.15:
        shape = "Curva invertida"
    else:
        shape = "Curva relativamente plana"
    return {
        "contracts": rows,
        "count": len(rows),
        "fresh_count": sum(row["market_status"] == "fresh" for row in rows),
        "stale_count": sum(row["market_status"] == "stale" for row in rows),
        "unknown_count": sum(row["market_status"] == "unknown" for row in rows),
        "short": fresh[0] if len(fresh) >= 2 else None,
        "long": fresh[-1] if len(fresh) >= 2 else None,
        "spread_pp": spread,
        "shape": shape,
    }


def _hollow_ring_mesh(rate: float, radius: float, *, segments: int = 48, tube_segments: int = 10):
    tube_radius = max(0.004, min(0.035, radius * 0.025))
    vertical_radius = max(0.008, min(0.02, tube_radius * 0.5))
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    first: list[int] = []
    second: list[int] = []
    third: list[int] = []

    for major_index in range(segments):
        major_angle = 2 * math.pi * major_index / segments
        for tube_index in range(tube_segments):
            tube_angle = 2 * math.pi * tube_index / tube_segments
            radial = radius + tube_radius * math.cos(tube_angle)
            xs.append(radial * math.cos(major_angle))
            ys.append(radial * math.sin(major_angle))
            zs.append(rate + vertical_radius * math.sin(tube_angle))

    for major_index in range(segments):
        next_major = (major_index + 1) % segments
        for tube_index in range(tube_segments):
            next_tube = (tube_index + 1) % tube_segments
            a = major_index * tube_segments + tube_index
            b = next_major * tube_segments + tube_index
            c = next_major * tube_segments + next_tube
            d = major_index * tube_segments + next_tube
            first.extend((a, a))
            second.extend((b, c))
            third.extend((c, d))
    return xs, ys, zs, first, second, third, tube_radius, vertical_radius


def build_di_stacked_ring_figure(contracts: list[dict[str, Any]], *, as_of: date | None = None):
    """Build hollow concentric DI rings elevated at each observed yield."""
    import plotly.graph_objects as go

    summary = summarize_di_curve(contracts, as_of=as_of)
    rows = summary["contracts"]
    figure = go.Figure()
    if not rows:
        return figure

    tenors = [row["tenor_years"] for row in rows]
    max_tenor = max(tenors) or 1.0
    radii = [0.14 + 0.86 * math.sqrt(max(0.0, tenor / max_tenor)) for tenor in tenors]
    tube_radii = []
    vertical_radii = []
    legend_colors = {}

    for row, radius, tenor in zip(rows, radii, tenors):
        xs, ys, zs, ii, jj, kk, tube_radius, vertical_radius = _hollow_ring_mesh(row["rate"], radius)
        tube_radii.append(tube_radius)
        vertical_radii.append(vertical_radius)
        group_label, ring_color, legend_color = _tenor_color(tenor, max_tenor)
        legend_colors[group_label] = legend_color
        figure.add_trace(go.Mesh3d(
            x=xs, y=ys, z=zs, i=ii, j=jj, k=kk,
            color=ring_color,
            opacity=0.68,
            flatshading=False,
            lighting={"ambient": 0.48, "diffuse": 0.78, "specular": 0.75, "roughness": 0.32, "fresnel": 0.22},
            lightposition={"x": 80, "y": -40, "z": 140},
            hoverinfo="skip",
            showlegend=False,
        ))
        angles = [2 * math.pi * segment / 64 for segment in range(65)]
        figure.add_trace(go.Scatter3d(
            x=[radius * math.cos(angle) for angle in angles],
            y=[radius * math.sin(angle) for angle in angles],
            z=[row["rate"] + vertical_radius * 1.03 for _ in angles],
            mode="lines",
            line={"color": ring_color, "width": 2},
            name=f"Anel completo · {row.get('symbol') or 'DI'}",
            hoverinfo="skip",
            showlegend=False,
        ))

    curve_lifts = [vertical_radius * 1.05 for vertical_radius in vertical_radii]
    figure.add_trace(go.Scatter3d(
        x=radii,
        y=[0.0] * len(rows),
        z=[row["rate"] + curve_lifts[index] for index, row in enumerate(rows)],
        mode="lines",
        line={"color": "#42f0d1", "width": 3},
        name="Curva DI · vencimentos observados",
        hoverinfo="skip",
        showlegend=True,
    ))

    label_indexes = set()
    label_count = min(12, len(rows))
    if label_count == 1:
        label_indexes.add(0)
    else:
        label_indexes = {round(index * (len(rows) - 1) / (label_count - 1)) for index in range(label_count)}
    labels = [str(row.get("symbol") or "") if index in label_indexes else "" for index, row in enumerate(rows)]
    custom = [[
        str(row.get("symbol") or "DI"),
        row["maturity_date"],
        f"{row['tenor_years']:.2f}",
        row["market_status"],
        f"{row.get('market_age_seconds'):.0f} s" if _number(row.get("market_age_seconds")) is not None else "idade indisponível",
        str(row.get("source") or row.get("provider") or "fonte compartilhada"),
        f"{row['rate']:.3f}",
    ] for row in rows]
    figure.add_trace(go.Scatter3d(
        x=radii,
        y=[0.0] * len(rows),
        z=[row["rate"] + curve_lifts[index] for index, row in enumerate(rows)],
        mode="markers+text",
        text=labels,
        textposition="top center",
        textfont={"size": 8, "color": "#dce8eb"},
        marker={
            "size": 4.5,
            "color": [_STATUS_COLORS[row["market_status"]] for row in rows],
            "line": {"color": "#06120f", "width": 0.7},
            "opacity": 1,
        },
        customdata=custom,
        hovertemplate=(
            "<b>%{customdata[0]}</b><br>Vencimento: %{customdata[1]}<br>"
            "Taxa DI: %{customdata[6]}% a.a.<br>Prazo: %{customdata[2]} anos<br>"
            "Estado: %{customdata[3]}<br>Idade do dado: %{customdata[4]}<br>Fonte: %{customdata[5]}<extra></extra>"
        ),
        showlegend=False,
    ))

    for label, color in legend_colors.items():
        figure.add_trace(go.Scatter3d(
            x=[None], y=[None], z=[None],
            mode="lines", name=label,
            line={"color": color, "width": 4},
            hoverinfo="skip",
        ))

    for status, label in (("fresh", "Fresco"), ("stale", "Atrasado"), ("unknown", "Idade desconhecida")):
        if any(row["market_status"] == status for row in rows):
            figure.add_trace(go.Scatter3d(
                x=[None], y=[None], z=[None],
                mode="markers", name=label,
                marker={"size": 6, "color": _STATUS_COLORS[status]},
                hoverinfo="skip",
            ))

    max_radius = max(radii) + max(tube_radii)
    min_rate = min(row["rate"] for row in rows)
    max_rate = max(row["rate"] for row in rows)
    rate_span = max(max_rate - min_rate, 0.3)
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0b1117",
        font={"color": "#dce6ec", "size": 11},
        height=670,
        margin={"l": 0, "r": 0, "t": 18, "b": 0},
        legend={"orientation": "h", "y": 1.02, "x": 0.01},
        hoverlabel={"bgcolor": "#111a22", "font": {"color": "#edf3f8"}},
        uirevision="summary-di-hollow-rings-v3",
        scene={
            "xaxis": {"title": "Prazo · raio normalizado", "range": [-max_radius * 1.18, max_radius * 1.18], "showbackground": False, "gridcolor": "#27323d", "zeroline": False},
            "yaxis": {"title": "", "showticklabels": False, "showgrid": False, "zeroline": False, "showbackground": False, "range": [-max_radius * 1.12, max_radius * 1.12]},
            "zaxis": {"title": "Taxa DI (% a.a.) · altura do anel", "range": [min_rate - rate_span * 0.18, max_rate + rate_span * 0.18], "showbackground": False, "gridcolor": "#27323d", "zeroline": False},
            "aspectmode": "manual",
            "aspectratio": {"x": 1.35, "y": 1.35, "z": 0.85},
            "camera": {"eye": {"x": 1.35, "y": 1.65, "z": 2.0}},
        },
    )
    return figure
