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


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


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


def _saucer_mesh(center_rate: float, center_tenor: float, radius: float, thickness: float, *, segments: int = 32):
    radii = (0.0, 0.24, 0.48, 0.72, 0.88, 1.0)
    profile = (0.0, -0.08, -0.15, -0.05, 0.22, 0.48)
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    top_start = 0
    for radial_index, radial in enumerate(radii):
        for segment in range(segments):
            angle = 2 * math.pi * segment / segments
            xs.append(center_rate + radius * radial * math.cos(angle))
            ys.append(radius * radial * math.sin(angle))
            zs.append(center_tenor + thickness * profile[radial_index])

    bottom_start = len(xs)
    for radial_index, radial in enumerate(radii):
        for segment in range(segments):
            angle = 2 * math.pi * segment / segments
            xs.append(center_rate + radius * radial * math.cos(angle))
            ys.append(radius * radial * math.sin(angle))
            zs.append(center_tenor - thickness * profile[radial_index])

    first: list[int] = []
    second: list[int] = []
    third: list[int] = []

    def add_surface(start: int, reverse: bool = False) -> None:
        for segment in range(segments):
            nxt = (segment + 1) % segments
            a, b = start + segment, start + segments + segment
            c, d = start + nxt, start + segments + nxt
            triangles = ((a, c, d), (a, d, b))
            if reverse:
                triangles = tuple((left, right, middle) for left, middle, right in triangles)
            for triangle in triangles:
                first.append(triangle[0])
                second.append(triangle[1])
                third.append(triangle[2])
        for radial_index in range(1, len(radii) - 1):
            inner = start + radial_index * segments
            outer = start + (radial_index + 1) * segments
            for segment in range(segments):
                nxt = (segment + 1) % segments
                triangles = ((inner + segment, inner + nxt, outer + nxt), (inner + segment, outer + nxt, outer + segment))
                if reverse:
                    triangles = tuple((left, right, middle) for left, middle, right in triangles)
                for triangle in triangles:
                    first.append(triangle[0])
                    second.append(triangle[1])
                    third.append(triangle[2])

    add_surface(top_start)
    add_surface(bottom_start, reverse=True)
    top_outer = top_start + (len(radii) - 1) * segments
    bottom_outer = bottom_start + (len(radii) - 1) * segments
    for segment in range(segments):
        nxt = (segment + 1) % segments
        for triangle in ((top_outer + segment, top_outer + nxt, bottom_outer + nxt), (top_outer + segment, bottom_outer + nxt, bottom_outer + segment)):
            first.append(triangle[0])
            second.append(triangle[1])
            third.append(triangle[2])
    return xs, ys, zs, first, second, third


def build_di_stacked_disc_figure(contracts: list[dict[str, Any]], *, as_of: date | None = None):
    """Build a 3D stack where disc centers trace yield and disc size encodes tenor."""
    import plotly.graph_objects as go

    summary = summarize_di_curve(contracts, as_of=as_of)
    rows = summary["contracts"]
    figure = go.Figure()
    if not rows:
        return figure

    max_tenor = max(row["tenor_years"] for row in rows) or 1.0
    rates = [row["rate"] for row in rows]
    tenors = [row["tenor_years"] for row in rows]
    radii = [0.07 + 0.31 * (max(0.0, min(1.0, tenor / max_tenor)) ** 0.72) for tenor in tenors]

    # The vertical separation follows actual maturity; local gaps keep the saucer rims stacked.
    for index, row in enumerate(rows):
        neighbors = []
        if index:
            neighbors.append(tenors[index] - tenors[index - 1])
        if index + 1 < len(rows):
            neighbors.append(tenors[index + 1] - tenors[index])
        nearest_gap = min((gap for gap in neighbors if gap > 0), default=0.12)
        thickness = min(max(radii[index] * 0.38, 0.025), nearest_gap * 0.82)
        xs, ys, zs, ii, jj, kk = _saucer_mesh(row["rate"], row["tenor_years"], radii[index], thickness)
        figure.add_trace(go.Mesh3d(
            x=xs, y=ys, z=zs, i=ii, j=jj, k=kk,
            color=_STATUS_COLORS[row["market_status"]],
            opacity=0.9,
            flatshading=False,
            lighting={"ambient": 0.48, "diffuse": 0.78, "specular": 0.75, "roughness": 0.32, "fresnel": 0.22},
            lightposition={"x": 80, "y": -40, "z": 140},
            hoverinfo="skip",
            showlegend=False,
        ))

    line_lift = [min(max(radii[index] * 0.38, 0.025), 0.04) for index in range(len(rows))]
    figure.add_trace(go.Scatter3d(
        x=rates,
        y=[0.0] * len(rows),
        z=[tenors[index] + line_lift[index] for index in range(len(rows))],
        mode="lines",
        line={"color": "#42f0d1", "width": 5},
        name="Curva DI · centros observados",
        hoverinfo="skip",
        showlegend=True,
    ))

    label_indexes = set()
    label_count = min(7, len(rows))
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
    ] for row in rows]
    figure.add_trace(go.Scatter3d(
        x=rates,
        y=[0.0] * len(rows),
        z=[tenors[index] + line_lift[index] * 1.8 for index in range(len(rows))],
        mode="markers+text",
        text=labels,
        textposition="top center",
        textfont={"size": 9, "color": "#dce8eb"},
        marker={
            "size": 4,
            "color": [_STATUS_COLORS[row["market_status"]] for row in rows],
            "line": {"color": "#06120f", "width": 0.7},
            "opacity": 1,
        },
        customdata=custom,
        hovertemplate=(
            "<b>%{customdata[0]}</b><br>Vencimento: %{customdata[1]}<br>"
            "Taxa DI: %{x:.3f}% a.a.<br>Prazo: %{customdata[2]} anos<br>"
            "Estado: %{customdata[3]}<br>Idade do dado: %{customdata[4]}<br>Fonte: %{customdata[5]}<extra></extra>"
        ),
        showlegend=False,
    ))

    for status, label in (("fresh", "Fresco"), ("stale", "Atrasado"), ("unknown", "Idade desconhecida")):
        if any(row["market_status"] == status for row in rows):
            figure.add_trace(go.Scatter3d(
                x=[None], y=[None], z=[None],
                mode="markers", name=label,
                marker={"size": 6, "color": _STATUS_COLORS[status]},
                hoverinfo="skip",
            ))

    max_radius = max(radii)
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0b1117",
        font={"color": "#dce6ec", "size": 11},
        height=670,
        margin={"l": 0, "r": 0, "t": 18, "b": 0},
        legend={"orientation": "h", "y": 1.02, "x": 0.01},
        hoverlabel={"bgcolor": "#111a22", "font": {"color": "#edf3f8"}},
        uirevision="summary-di-stacked-discs-v1",
        scene={
            "xaxis": {"title": "Taxa DI (% a.a.) · posição do centro", "showbackground": False, "gridcolor": "#27323d", "zeroline": False},
            "yaxis": {"title": "", "showticklabels": False, "showgrid": False, "zeroline": False, "showbackground": False, "range": [-max_radius * 1.2, max_radius * 1.2]},
            "zaxis": {"title": "Prazo até vencimento · anos", "showbackground": False, "gridcolor": "#27323d", "zeroline": False},
            "aspectmode": "manual",
            "aspectratio": {"x": 1.6, "y": 0.85, "z": 1.25},
            "camera": {"eye": {"x": 1.65, "y": 2.1, "z": 1.2}},
        },
    )
    return figure
