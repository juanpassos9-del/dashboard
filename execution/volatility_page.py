"""On-demand Deribit volatility surface page."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import plotly.graph_objects as go
import streamlit as st
import websocket

from execution.volatility_pipeline import ASSETS, DeribitProvider, _utc_now, normalize_chain
from execution.volatility_math import fit_raw_svi, fit_ssvi_surface, raw_svi_total_variance, ssvi_total_variance, validate_calendar
from execution.volatility_interpretation import (
    build_surface_thermometer,
    build_volatility_interpretation,
    summarize_index_history,
)
from execution.market_report_sources import volatility_snapshot

LOCAL_TZ = ZoneInfo("America/Sao_Paulo")


def _receive_ws_marks(timeout_seconds: float = 2.5) -> tuple[dict[str, dict[str, dict]], dict[str, int], str | None]:
    marks = {asset: {} for asset in ASSETS}
    counts = {asset: 0 for asset in ASSETS}
    connection = None
    try:
        connection = websocket.create_connection("wss://www.deribit.com/ws/api/v2", timeout=timeout_seconds)
        channels = [f"markprice.options.{asset.lower()}_usd" for asset in ASSETS]
        connection.send(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "public/subscribe", "params": {"channels": channels},
        }))
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            try:
                message = json.loads(connection.recv())
            except websocket.WebSocketTimeoutException:
                break
            if message.get("id") == 1 and message.get("error"):
                raise RuntimeError("Deribit rejeitou a assinatura WebSocket")
            params = message.get("params") or {}
            channel = params.get("channel", "")
            asset = "BTC" if ".btc_" in channel else "ETH" if ".eth_" in channel else None
            if asset and channel.startswith("markprice.options."):
                data = params.get("data")
                rows = data if isinstance(data, list) else [data]
                for row in rows:
                    if isinstance(row, dict) and row.get("instrument_name"):
                        marks[asset][row["instrument_name"]] = row
                        counts[asset] += 1
        return marks, counts, None
    except Exception as exc:
        return marks, counts, f"WebSocket indisponível nesta coleta ({type(exc).__name__}); marcações REST mantidas."
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


@st.cache_data(ttl=15, show_spinner=False)
def collect_deribit_surface_data() -> dict:
    provider = DeribitProvider()
    marks, ws_counts, ws_warning = _receive_ws_marks()
    captured_at = _utc_now()
    assets: dict[str, dict] = {}
    asset_errors: dict[str, str] = {}
    for asset in ASSETS:
        try:
            instruments, summaries = provider.fetch_chain(asset)
            index_price = provider.fetch_index_price(asset)
            try:
                index_history = provider.fetch_index_history(asset)
            except Exception:
                index_history = []
            rows, quality = normalize_chain(asset, instruments, summaries, marks[asset], received_at=captured_at, index_price=index_price)
            assets[asset] = {
                "quotes": rows,
                "quality": quality,
                "websocket_mark_rows": ws_counts[asset],
                "index_price": index_price,
                "index_history": index_history,
            }
        except Exception as exc:
            asset_errors[asset] = f"{type(exc).__name__}: coleta indisponível"
    if not assets:
        raise RuntimeError("Deribit não retornou dados válidos para BTC ou ETH")
    return {"captured_at": captured_at.isoformat(), "assets": assets, "asset_errors": asset_errors, "websocket_warning": ws_warning}


def build_observed_surface(quotes: list[dict], max_dte: int = 90, x_points: int = 55) -> dict:
    """Build a no-extrapolation IV mesh from fresh OTM quotes, retaining observed points."""
    groups: dict[str, list[dict]] = {}
    observed: list[dict] = []
    for quote in quotes:
        strike = quote.get("strike")
        underlying = quote.get("underlying_price")
        iv = quote.get("mark_iv") or quote.get("mid_iv")
        dte = quote.get("days_to_expiration")
        age = quote.get("data_age_seconds")
        bid, ask = quote.get("bid_price"), quote.get("ask_price")
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (strike, underlying, iv, dte, age)):
            continue
        if strike <= 0 or underlying <= 0 or iv <= 0 or dte <= 0 or dte > max_dte or age > 60:
            continue
        if not (isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid > 0 and ask >= bid):
            continue
        log_moneyness = math.log(strike / underlying)
        option_type = quote.get("option_type")
        if log_moneyness < -0.02 and option_type != "put":
            continue
        if log_moneyness > 0.02 and option_type != "call":
            continue
        item = {"k": log_moneyness, "iv": iv * 100, "dte": dte, "expiration": quote.get("expiration"),
                "option_type": option_type, "instrument_name": quote.get("instrument_name"), "age": age}
        observed.append(item)
        groups.setdefault(str(quote.get("expiration")), []).append(item)

    expiries = []
    for expiration, points in groups.items():
        buckets: dict[float, list[float]] = {}
        for point in points:
            key = round(point["k"], 5)
            buckets.setdefault(key, []).append(point["iv"])
        x = np.array(sorted(buckets), dtype=float)
        iv = np.array([float(np.mean(buckets[key])) for key in x], dtype=float)
        if len(x) < 3:
            continue
        expiries.append({"expiration": expiration, "dte": float(np.mean([p["dte"] for p in points])), "x": x, "iv": iv})
    expiries.sort(key=lambda row: row["dte"])
    if len(expiries) < 2:
        return {"ready": False, "reason": "Cobertura insuficiente: são necessários ao menos dois vencimentos com três strikes válidos cada.",
                "observed_count": len(observed), "expiry_count": len(expiries)}

    x_min = min(row["x"][0] for row in expiries)
    x_max = max(row["x"][-1] for row in expiries)
    x_grid = np.linspace(x_min, x_max, max(20, x_points))
    z_grid = np.full((len(expiries), len(x_grid)), np.nan, dtype=float)
    expiry_rows = []
    for row_index, expiry in enumerate(expiries):
        inside = (x_grid >= expiry["x"][0]) & (x_grid <= expiry["x"][-1])
        z_grid[row_index, inside] = np.interp(x_grid[inside], expiry["x"], expiry["iv"])
        near_atm = np.abs(expiry["x"]) <= 0.02
        expiry_rows.append({
            "expiration": expiry["expiration"],
            "dte": expiry["dte"],
            "valid_strikes": len(expiry["x"]),
            "atm_iv_pct": float(np.mean(expiry["iv"][near_atm])) if near_atm.any() else None,
            "min_iv_pct": float(np.min(expiry["iv"])),
            "max_iv_pct": float(np.max(expiry["iv"])),
        })
    point_x = np.array([point["k"] for point in observed])
    point_y = np.array([point["dte"] for point in observed])
    point_z = np.array([point["iv"] for point in observed])
    return {
        "ready": True,
        "x": x_grid,
        "y": np.array([row["dte"] for row in expiries]),
        "z": z_grid,
        "observed_x": point_x,
        "observed_y": point_y,
        "observed_z": point_z,
        "observed_count": len(observed),
        "observed_points": observed,
        "expiry_count": len(expiries),
        "expiry_rows": expiry_rows,
        "supported_k_range": (float(x_min), float(x_max)),
    }


def calibrate_svi_slices(quotes: list[dict], max_dte: int = 90) -> tuple[list[dict], dict]:
    groups: dict[str, list[dict]] = {}
    for quote in quotes:
        strike = quote.get("strike")
        forward = quote.get("forward_price")
        dte = quote.get("days_to_expiration")
        age = quote.get("data_age_seconds")
        iv = quote.get("mark_iv") or quote.get("mid_iv")
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (strike, forward, dte, age, iv)):
            continue
        if strike <= 0 or forward <= 0 or dte <= 0 or dte > max_dte or age > 60 or iv <= 0:
            continue
        groups.setdefault(str(quote.get("expiration")), []).append({
            "k": math.log(strike / forward),
            "iv": iv,
            "time_years": quote.get("time_to_expiration_seconds", dte * 86400) / (365 * 86400),
        })
    models = []
    diagnostics = []
    for expiration, points in groups.items():
        fit = fit_raw_svi(points)
        fit["expiration"] = expiration
        models.append(fit)
        diagnostics.append({
            "vencimento": expiration,
            "pontos": fit.get("point_count", len(points)),
            "ajuste válido": fit.get("valid", False),
            "RMSE IV (p.p.)": fit.get("rmse_iv_points"),
            "motivo": fit.get("reason"),
        })
    calendar = validate_calendar(models)
    diagnostics_by_expiry = {row["vencimento"]: row for row in diagnostics}
    for model in models:
        diagnostics_by_expiry[model["expiration"]]["calendário global"] = calendar["valid"]
    return models, {"calendar": calendar, "rows": diagnostics, "valid_slices": sum(m.get("valid", False) for m in models)}


def build_svi_surface(surface: dict, models: list[dict]) -> dict | None:
    valid_models = {model["expiration"]: model for model in models if model.get("valid")}
    rows = []
    dtes = []
    for expiry in surface.get("expiry_rows", []):
        model = valid_models.get(expiry["expiration"])
        if model is None:
            continue
        k_min, k_max = model["validation"]["tested_k_domain"]
        inside = (surface["x"] >= k_min) & (surface["x"] <= k_max)
        z = np.full(len(surface["x"]), np.nan)
        total_variance = raw_svi_total_variance(surface["x"][inside], **model["parameters"])
        z[inside] = np.sqrt(np.maximum(total_variance, 0) / model["time_years"]) * 100
        rows.append(z)
        dtes.append(expiry["dte"])
    if len(rows) < 2:
        return None
    return {"x": surface["x"], "y": np.asarray(dtes), "z": np.vstack(rows)}


def calibrate_ssvi_slices(quotes: list[dict], max_dte: int = 90) -> dict:
    groups: dict[str, list[dict]] = {}
    times: dict[str, float] = {}
    for quote in quotes:
        strike, forward = quote.get("strike"), quote.get("forward_price")
        dte, age = quote.get("days_to_expiration"), quote.get("data_age_seconds")
        iv = quote.get("mark_iv") or quote.get("mid_iv")
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (strike, forward, dte, age, iv)):
            continue
        if strike <= 0 or forward <= 0 or dte <= 0 or dte > max_dte or age > 60 or iv <= 0:
            continue
        expiration = str(quote.get("expiration"))
        time_years = quote.get("time_to_expiration_seconds", dte * 86400) / (365 * 86400)
        if time_years <= 0:
            continue
        groups.setdefault(expiration, []).append({"k": math.log(strike / forward), "iv": iv})
        times[expiration] = time_years
    slices = [{"expiration": expiry, "time_years": times[expiry], "points": points} for expiry, points in groups.items()]
    return fit_ssvi_surface(slices)


def build_ssvi_surface(surface: dict, model: dict) -> dict | None:
    if not model.get("valid"):
        return None
    k_min, k_max = model["validation"]["common_k_domain"]
    if k_min >= k_max:
        return None
    x_grid = np.linspace(k_min, k_max, 55)
    params = model["parameters"]
    rows = []
    dtes = []
    model_by_expiry = {item["expiration"]: item for item in model["slices"]}
    for expiry in surface.get("expiry_rows", []):
        item = model_by_expiry.get(expiry["expiration"])
        if item is None:
            continue
        total_variance = ssvi_total_variance(x_grid, item["theta"], params["rho"], params["eta"], params["gamma"])
        rows.append(np.sqrt(total_variance / item["time_years"]) * 100)
        dtes.append(expiry["dte"])
    if len(rows) < 3:
        return None
    return {"x": x_grid, "y": np.asarray(dtes), "z": np.vstack(rows)}


def build_skew_term_rows(quotes: list[dict], max_dte: int = 90) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for quote in quotes:
        strike, forward = quote.get("strike"), quote.get("forward_price")
        dte, age = quote.get("days_to_expiration"), quote.get("data_age_seconds")
        iv = quote.get("mark_iv") or quote.get("mid_iv")
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (strike, forward, dte, age, iv)):
            continue
        bid, ask = quote.get("bid_price"), quote.get("ask_price")
        if strike <= 0 or forward <= 0 or dte <= 0 or dte > max_dte or age > 60 or iv <= 0:
            continue
        if not (isinstance(bid, (int, float)) and isinstance(ask, (int, float)) and bid > 0 and ask >= bid):
            continue
        k = math.log(strike / forward)
        t = quote.get("time_to_expiration_seconds", dte * 86400) / (365 * 86400)
        if t <= 0:
            continue
        sigma = iv
        d1 = (-k + 0.5 * sigma * sigma * t) / (sigma * math.sqrt(t))
        delta_abs = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
        if quote.get("option_type") == "put":
            delta_abs = 1 - delta_abs
        grouped.setdefault(str(quote.get("expiration")), []).append({
            "dte": dte, "k": k, "iv": iv * 100, "type": quote.get("option_type"), "abs_delta": delta_abs,
        })
    result = []
    for expiration, points in grouped.items():
        atm_points = [p for p in points if abs(p["k"]) <= 0.02]
        atm = float(np.mean([p["iv"] for p in atm_points])) if atm_points else None
        row = {"vencimento": expiration, "DTE": float(np.mean([p["dte"] for p in points])), "ATM IV %": atm}
        for target, suffix in ((0.25, "25D"), (0.10, "10D")):
            wings = {}
            for option_type in ("call", "put"):
                candidates = sorted((p["abs_delta"], p["iv"]) for p in points if p["type"] == option_type and p["abs_delta"] <= 0.55)
                below = [p for p in candidates if p[0] <= target]
                above = [p for p in candidates if p[0] >= target]
                if below and above:
                    left, right = below[-1], above[0]
                    wings[option_type] = left[1] if right[0] == left[0] else left[1] + (right[1] - left[1]) * (target - left[0]) / (right[0] - left[0])
            if "call" in wings and "put" in wings:
                row[f"RR {suffix} p.p."] = wings["call"] - wings["put"]
                row[f"BF {suffix} p.p."] = (wings["call"] + wings["put"]) / 2 - atm if atm is not None else None
            else:
                row[f"RR {suffix} p.p."] = None
                row[f"BF {suffix} p.p."] = None
        result.append(row)
    result.sort(key=lambda row: row["DTE"])
    for index, row in enumerate(result):
        row["Forward vol %"] = None
        row["Forward variance status"] = "sem par anterior"
        if index == 0 or row["ATM IV %"] is None or result[index - 1]["ATM IV %"] is None:
            continue
        prior = result[index - 1]
        t1, t2 = prior["DTE"] / 365.0, row["DTE"] / 365.0
        if t2 <= t1:
            row["Forward variance status"] = "ordem de vencimento inválida"
            continue
        iv1, iv2 = prior["ATM IV %"] / 100, row["ATM IV %"] / 100
        forward_variance = (iv2 * iv2 * t2 - iv1 * iv1 * t1) / (t2 - t1)
        if forward_variance < 0:
            row["Forward variance status"] = "variância forward negativa; sinalizar"
        else:
            row["Forward vol %"] = math.sqrt(forward_variance) * 100
            row["Forward variance status"] = "calculada"
    return result


def add_session_snapshot(
    asset: str,
    captured_at: str,
    surface: dict,
    analytics_rows: list[dict],
    underlying_price: float | None = None,
) -> None:
    if not surface.get("ready"):
        return
    history = st.session_state.setdefault("vie_session_history", [])
    if any(snapshot.get("asset") == asset and snapshot.get("captured_at") == captured_at for snapshot in history):
        return
    history.append({
        "asset": asset,
        "captured_at": captured_at,
        "underlying_price": underlying_price,
        "x": surface["x"].tolist(),
        "y": surface["y"].tolist(),
        "z": surface["z"].tolist(),
        "observed_x": surface["observed_x"].tolist(),
        "observed_y": surface["observed_y"].tolist(),
        "observed_z": surface["observed_z"].tolist(),
        "analytics": analytics_rows,
    })
    del history[:-40]


def compare_surface_snapshots(current: dict, historical: dict) -> dict | None:
    current_x, old_x = np.asarray(current["x"], dtype=float), np.asarray(historical["x"], dtype=float)
    x_min, x_max = max(float(np.min(current_x)), float(np.min(old_x))), min(float(np.max(current_x)), float(np.max(old_x)))
    if x_min >= x_max:
        return None
    x_grid = np.linspace(x_min, x_max, 45)
    current_y, old_y = np.asarray(current["y"], dtype=float), np.asarray(historical["y"], dtype=float)
    current_z, old_z = np.asarray(current["z"], dtype=float), np.asarray(historical["z"], dtype=float)
    rows = []
    dtes = []
    used_old = set()
    for index, dte in enumerate(current_y):
        matches = [(abs(float(old_dte - dte)), old_index) for old_index, old_dte in enumerate(old_y) if old_index not in used_old]
        if not matches:
            continue
        distance, old_index = min(matches)
        if distance > 0.10:
            continue
        used_old.add(old_index)
        current_valid = np.isfinite(current_z[index])
        old_valid = np.isfinite(old_z[old_index])
        common_current = current_x[current_valid]
        common_old = old_x[old_valid]
        low = max(float(common_current.min()) if common_current.size else math.inf,
                  float(common_old.min()) if common_old.size else math.inf)
        high = min(float(common_current.max()) if common_current.size else -math.inf,
                   float(common_old.max()) if common_old.size else -math.inf)
        inside = (x_grid >= low) & (x_grid <= high)
        if inside.sum() < 3:
            continue
        now_iv = np.interp(x_grid[inside], common_current, current_z[index][current_valid])
        old_iv = np.interp(x_grid[inside], common_old, old_z[old_index][old_valid])
        delta = np.full(len(x_grid), np.nan)
        delta[inside] = now_iv - old_iv
        rows.append(delta)
        dtes.append(float(dte))
    if not rows:
        return None
    return {"x": x_grid, "y": np.asarray(dtes), "z": np.vstack(rows)}


def _surface_figure(surface: dict, asset: str, surface_name: str = "Interpolação observada") -> go.Figure:
    figure = go.Figure()
    figure.add_trace(go.Surface(
        x=surface["x"], y=surface["y"], z=surface["z"],
        colorscale="Turbo", opacity=0.9, connectgaps=False,
        colorbar={"title": "IV %", "thickness": 14},
        hovertemplate="Log-moneyness: %{x:.3f}<br>DTE: %{y:.2f}<br>IV: %{z:.2f}%<extra>Malha interpolada</extra>",
        name=surface_name,
    ))
    figure.add_trace(go.Scatter3d(
        x=surface["observed_x"], y=surface["observed_y"], z=surface["observed_z"],
        mode="markers", name="Contratos observados",
        marker={"size": 2.5, "color": "#F8FAFC", "opacity": 0.8},
        hovertemplate="Log-moneyness: %{x:.3f}<br>DTE: %{y:.2f}<br>IV observada: %{z:.2f}%<extra>Deribit</extra>",
    ))
    figure.update_layout(
        height=610, margin={"l": 0, "r": 0, "t": 25, "b": 0},
        paper_bgcolor="#0b1016", plot_bgcolor="#0b1016", font={"color": "#d8e1eb", "size": 11},
        uirevision=f"vie-{asset}",
        scene={
        "xaxis_title": "Log-moneyness ln(K/F)",
            "yaxis_title": "Dias até vencimento",
            "zaxis_title": "Volatilidade implícita (%)",
            "bgcolor": "#0b1016",
            "xaxis": {"gridcolor": "#26313d", "zerolinecolor": "#d4a83c"},
            "yaxis": {"gridcolor": "#26313d"},
            "zaxis": {"gridcolor": "#26313d"},
            "camera": {"eye": {"x": 1.65, "y": 1.7, "z": 0.95}},
        },
        legend={"orientation": "h", "y": 1.02, "x": 0.02},
    )
    return figure


def _render_decision_context(context: dict) -> None:
    st.markdown("### Contexto para decisão")
    columns = st.columns(3)
    with columns[0]:
        st.markdown(f"**Preço · movimento observado**  \n{context['price_label']}")
        values = []
        if context.get("return_24h_pct") is not None:
            values.append(f"24h {context['return_24h_pct']:+.2f}%")
        if context.get("return_7d_pct") is not None:
            values.append(f"7d {context['return_7d_pct']:+.2f}%")
        st.caption(" · ".join(values) if values else "Histórico horário indisponível ou incompleto.")
    for column, horizon in zip(columns[1:], ("7D", "30D")):
        comparison = context["comparisons"].get(horizon)
        with column:
            st.markdown(f"**IV atual vs RV passada · {horizon}**")
            if comparison:
                st.markdown(f"**{comparison['label']}** · {comparison['difference_pp']:+.2f} p.p.")
                st.caption(f"IV {comparison['iv_pct']:.2f}% · RV passada {comparison['rv_pct']:.2f}%")
            else:
                st.caption("Sem par observado suficiente para comparar sem extrapolação.")
    st.markdown(f"**Hipótese de volatilidade:** {context['volatility_label']}  \n{context['volatility_detail']}")
    st.caption(f"Assimetria: {context['skew_label']} · {context['repricing']}")
    st.caption(context["data_note"])


def _surface_thermometer_figure(thermometer: dict) -> go.Figure:
    change = thermometer["iv_change"]
    price_move = thermometer["price_change_pct"]
    iv_move = change["median_pp"]
    x_bound = max(abs(price_move) * 1.35, 0.25)
    y_bound = max(abs(iv_move) * 1.35, 0.25)
    figure = go.Figure()
    quadrants = [
        (-x_bound, 0, 0, y_bound, "rgba(191, 78, 68, 0.13)", "Preço caiu · IV expandiu"),
        (0, x_bound, 0, y_bound, "rgba(58, 158, 132, 0.12)", "Preço subiu · IV expandiu"),
        (-x_bound, 0, -y_bound, 0, "rgba(86, 122, 150, 0.12)", "Preço caiu · IV comprimiu"),
        (0, x_bound, -y_bound, 0, "rgba(86, 151, 157, 0.12)", "Preço subiu · IV comprimiu"),
    ]
    for x0, x1, y0, y1, color, label in quadrants:
        figure.add_shape(type="rect", x0=x0, x1=x1, y0=y0, y1=y1,
                         fillcolor=color, line={"width": 0}, layer="below")
        figure.add_annotation(x=(x0 + x1) / 2, y=(y0 + y1) / 2, text=label,
                              showarrow=False, font={"size": 10, "color": "#9eabb8"})
    figure.add_trace(go.Scatter(
        x=[price_move], y=[iv_move], mode="markers",
        marker={"size": 13, "color": "#f2c14e", "line": {"color": "#f8fafc", "width": 1}},
        hovertemplate="Preço: %{x:+.3f}%<br>IV mediana: %{y:+.3f} p.p.<extra></extra>",
        showlegend=False,
    ))
    figure.update_layout(
        height=290, margin={"l": 12, "r": 12, "t": 8, "b": 8},
        paper_bgcolor="#0b1016", plot_bgcolor="#0b1016",
        font={"color": "#d8e1eb", "size": 10},
        xaxis={"title": "Variação do preço (%)", "range": [-x_bound, x_bound], "zeroline": True,
               "zerolinecolor": "#8995a2", "gridcolor": "#26313d", "fixedrange": True},
        yaxis={"title": "Variação mediana da IV (p.p.)", "range": [-y_bound, y_bound], "zeroline": True,
               "zerolinecolor": "#8995a2", "gridcolor": "#26313d", "fixedrange": True},
        hovermode="closest",
    )
    return figure


def _render_surface_thermometer(thermometer: dict) -> None:
    st.markdown("### Termômetro · preço e superfície")
    if thermometer.get("status") != "READY":
        st.info(thermometer["message"])
        return
    st.info(f"**{thermometer['label']}** · {thermometer['message']}")
    change = thermometer["iv_change"]
    values = st.columns(6)
    values[0].metric("Preço", f"{thermometer['price_change_pct']:+.2f}%")
    values[1].metric("IV · mediana", f"{change['median_pp']:+.2f} p.p.")
    values[2].metric("IV · ATM", f"{change['atm_pp']:+.2f} p.p." if change["atm_pp"] is not None else "—")
    values[3].metric("IV · asa puts", f"{change['put_wing_pp']:+.2f} p.p." if change["put_wing_pp"] is not None else "—")
    values[4].metric("IV · asa calls", f"{change['call_wing_pp']:+.2f} p.p." if change["call_wing_pp"] is not None else "—")
    rr_change = thermometer.get("rr25_change_pp")
    values[5].metric("RR25", f"{rr_change:+.2f} p.p." if rr_change is not None else "—")
    elapsed = thermometer.get("elapsed_seconds")
    elapsed_text = f"Intervalo entre capturas: {elapsed / 60:.1f} min." if elapsed is not None else "Intervalo entre capturas indisponível."
    rr_count = thermometer.get("rr25_matched_expiries", 0)
    rr_text = f"RR25 mediano em {rr_count} vencimento(s) comum(ns)." if rr_count else "RR25 sem vencimentos comuns válidos."
    st.plotly_chart(_surface_thermometer_figure(thermometer), use_container_width=True,
                    config={"displaylogo": False, "responsive": True})
    st.caption(f"{elapsed_text} {rr_text} Mudanças brutas, sem escore ou limiar estatístico calibrado.")


def pagina_volatilidade() -> dict | None:
    st.markdown("## Volatility Intelligence")
    st.caption("Deribit · BTC/ETH · coleta sob demanda · contratos observados separados da malha interpolada")
    refresh = st.button("Atualizar coleta", icon="🔄", key="vie_refresh")
    if refresh:
        collect_deribit_surface_data.clear()
    try:
        with st.spinner("Consultando a cadeia pública e capturando marks WebSocket..."):
            data = collect_deribit_surface_data()
    except Exception as exc:
        st.error(f"Coleta Deribit indisponível: {type(exc).__name__}. Nenhuma superfície nova foi criada.")
        return

    controls = st.columns([1, 1, 3])
    available_assets = list(data["assets"])
    asset = controls[0].selectbox("Ativo", available_assets, key="vie_asset")
    max_dte = controls[1].selectbox("Horizonte", [30, 60, 90, 180], index=2, format_func=lambda value: f"{value} DTE", key="vie_max_dte")
    for unavailable_asset, message in data.get("asset_errors", {}).items():
        st.warning(f"{unavailable_asset}: {message}")
    captured = datetime.fromisoformat(data["captured_at"]).astimezone(LOCAL_TZ)
    item = data["assets"][asset]
    quotes = item["quotes"]
    quality = item["quality"]
    market_history = summarize_index_history(item.get("index_history", []), data.get("captured_at"))
    surface = build_observed_surface(quotes, int(max_dte))
    median_underlying = item.get("index_price")
    fresh_ages = [row["data_age_seconds"] for row in quotes if isinstance(row.get("data_age_seconds"), (int, float))]
    median_age = float(np.median(fresh_ages)) if fresh_ages else None
    if quality.get("fresh_quotes", 0) == 0:
        source_status = "STALE"
    elif item["websocket_mark_rows"] > 0:
        source_status = "WS recebido"
    else:
        source_status = "REST · snapshot"

    metrics = st.columns(6)
    metrics[0].metric("Ativo", asset)
    metrics[1].metric("Preço subjacente", f"{median_underlying:,.2f}" if median_underlying is not None else "—")
    metrics[2].metric("Contratos válidos", f"{quality['quality_valid_quotes']:,} / {quality['normalized_quotes']:,}")
    metrics[3].metric("Vencimentos", f"{surface.get('expiry_count', 0)}")
    metrics[4].metric("Idade mediana", f"{median_age:.1f} s" if median_age is not None else "—")
    metrics[5].metric("Fonte", source_status)
    st.caption(f"Captura {captured:%d/%m/%Y %H:%M:%S} BRT · Deribit REST + WebSocket · cache de 15 s · sem armazenamento histórico nesta página")
    if data.get("websocket_warning"):
        st.warning(data["websocket_warning"])
    if item["websocket_mark_rows"] == 0:
        st.info("Esta captura não recebeu marks pela janela WebSocket; a IV da superfície vem do REST da Deribit.")

    if not surface["ready"]:
        interpretation = build_volatility_interpretation(
            asset=asset,
            quality=quality,
            surface=surface,
            skew_rows=[],
            selected_model="Observacional",
            model_diagnostics={},
            market_history=market_history,
        )
        _render_decision_context(interpretation["decision_context"])
        st.markdown("### Inteligência da superfície")
        st.caption(interpretation["status"])
        st.markdown(f"**{interpretation['headline']}**")
        for section in interpretation["sections"]:
            st.markdown(f"**{section['title']}**  \n{section['text']}")
        st.warning("Limitações da leitura: " + "; ".join(interpretation["limitations"]) + ".")
        st.caption(interpretation["disclaimer"])
        return volatility_snapshot(asset, interpretation, quality, data["captured_at"])
    svi_models, svi_diagnostics = calibrate_svi_slices(quotes, int(max_dte))
    calendar_check = svi_diagnostics["calendar"]
    ssvi_model = calibrate_ssvi_slices(quotes, int(max_dte))
    fitted_surface = build_ssvi_surface(surface, ssvi_model)
    fitted_label = "SSVI validado no domínio"
    if calendar_check["valid"] and svi_diagnostics["valid_slices"] >= 2:
        if fitted_surface is None:
            fitted_surface = build_svi_surface(surface, svi_models)
            fitted_label = "Raw SVI validado no domínio"
    display_surface = {**surface, **fitted_surface} if fitted_surface else surface
    selected_model = "SSVI" if fitted_surface and fitted_label.startswith("SSVI") else "Raw SVI" if fitted_surface else "Observacional"
    model_diagnostics = ssvi_model if selected_model == "SSVI" else svi_diagnostics if selected_model == "Raw SVI" else {}
    skew_rows = build_skew_term_rows(quotes, int(max_dte))
    prior_history = [snapshot for snapshot in st.session_state.get("vie_session_history", [])
                     if snapshot.get("asset") == asset and snapshot.get("captured_at") != data["captured_at"]]
    prior_snapshot = prior_history[-1] if prior_history else None
    deformation = compare_surface_snapshots(display_surface, prior_snapshot) if prior_snapshot else None
    thermometer = build_surface_thermometer(
        current_price=median_underlying,
        current_captured_at=data["captured_at"],
        current_analytics=skew_rows,
        prior_snapshot=prior_snapshot,
        deformation=deformation,
    )
    interpretation = build_volatility_interpretation(
        asset=asset,
        quality=quality,
        surface=surface,
        skew_rows=skew_rows,
        selected_model=selected_model,
        model_diagnostics=model_diagnostics,
        deformation=deformation,
        market_history=market_history,
    )
    _render_decision_context(interpretation["decision_context"])
    _render_surface_thermometer(thermometer)
    st.markdown("### Inteligência da superfície")
    st.caption(interpretation["status"])
    st.markdown(f"**{interpretation['headline']}**")
    interp_cols = st.columns(2)
    for index, section in enumerate(interpretation["sections"]):
        with interp_cols[index % 2]:
            st.markdown(f"**{section['title']}**  \n{section['text']}")
    if interpretation["limitations"]:
        st.warning("Limitações da leitura: " + "; ".join(interpretation["limitations"]) + ".")
    st.caption(interpretation["disclaimer"])

    figure = _surface_figure(display_surface, asset, fitted_label if fitted_surface else "Interpolação observada")
    st.plotly_chart(figure, use_container_width=True, config={"displaylogo": False, "scrollZoom": True, "responsive": True})
    if fitted_surface:
        st.caption(f"{fitted_label}; butterfly e calendário passaram nos domínios observados. Sem extrapolação.")
    else:
        st.caption("O ajuste SVI/calendário não passou ou faltou cobertura; exibindo interpolação linear dentro dos strikes observados, sem extrapolação.")

    if skew_rows:
        st.markdown("### Skew e estrutura temporal")
        st.caption("RR/BF usam IV observada e delta forward não ajustado calculado pelo modelo; não são os Greeks de ticker da Deribit.")
        st.dataframe(skew_rows, use_container_width=True, hide_index=True)
        atm_row = next((row for row in skew_rows if row.get("ATM IV %") is not None), None)
        if atm_row and median_underlying is not None:
            atm_iv = atm_row["ATM IV %"] / 100
            expected_1h = median_underlying * atm_iv * math.sqrt(1 / (365 * 24))
            expected_24h = median_underlying * atm_iv * math.sqrt(1 / 365)
            em = st.columns(3)
            em[0].metric("ATM IV · vencimento curto", f"{atm_row['ATM IV %']:.2f}%")
            em[1].metric("Amplitude 1h · aproximação", f"±{expected_1h:,.2f}")
            em[2].metric("Amplitude 24h · aproximação", f"±{expected_24h:,.2f}")
            st.caption("Expected move simétrico aproximado pela IV; não é probabilidade física nem projeção direcional.")

    add_session_snapshot(asset, data["captured_at"], display_surface, skew_rows, median_underlying)
    history = [snapshot for snapshot in st.session_state.get("vie_session_history", []) if snapshot["asset"] == asset]
    if history:
        st.markdown("### Replay desta sessão")
        labels = [snapshot["captured_at"] for snapshot in history]
        selected = st.selectbox("Snapshot capturado nesta sessão", labels, index=len(labels) - 1, key="vie_replay_snapshot")
        historical = next(snapshot for snapshot in history if snapshot["captured_at"] == selected)
        if selected != data["captured_at"]:
            replay_surface = {
                "x": np.asarray(historical["x"]), "y": np.asarray(historical["y"]), "z": np.asarray(historical["z"]),
                "observed_x": np.asarray(historical["observed_x"]), "observed_y": np.asarray(historical["observed_y"]),
                "observed_z": np.asarray(historical["observed_z"]),
            }
            st.plotly_chart(_surface_figure(replay_surface, asset, "Snapshot capturado"), use_container_width=True,
                            config={"displaylogo": False, "scrollZoom": True, "responsive": True})
            delta_surface = compare_surface_snapshots(display_surface, historical)
            if delta_surface:
                st.markdown("#### Deformação desde o snapshot selecionado")
                st.plotly_chart(go.Figure(go.Heatmap(
                    x=delta_surface["x"], y=delta_surface["y"], z=delta_surface["z"],
                    colorscale="RdBu", zmid=0, colorbar={"title": "Δ IV p.p."},
                    hovertemplate="k: %{x:.3f}<br>DTE: %{y:.2f}<br>Δ IV: %{z:.2f} p.p.<extra></extra>",
                )).update_layout(height=340, margin={"l": 0, "r": 0, "t": 10, "b": 0},
                                 paper_bgcolor="#0b1016", plot_bgcolor="#0b1016", font={"color": "#d8e1eb"}),
                                use_container_width=True, config={"displaylogo": False, "responsive": True})
            else:
                st.caption("Sem maturidades e faixa de moneyness comuns suficientes para calcular deformação.")
        st.caption(f"Snapshots mantidos apenas na sessão atual: {len(history)}. Fechar a sessão limpa este replay; não há worker ou armazenamento histórico ativo.")
    with st.expander("Cobertura por vencimento", expanded=False):
        st.dataframe(surface["expiry_rows"], use_container_width=True, hide_index=True)
    with st.expander("Qualidade da coleta", expanded=False):
        st.json({
            "ativo": asset,
            "origem_IV": quality["mark_iv_source_counts"],
            "contratos_com_bid_ask_valido": quality["quality_valid_quotes"],
            "rejeicoes": quality["rejected"],
            "marks_WebSocket": item["websocket_mark_rows"],
            "calibracao_Raw_SVI": {"fatias_validas": svi_diagnostics["valid_slices"], "calendar": calendar_check},
            "calibracao_SSVI": ssvi_model,
        })
    if svi_diagnostics["rows"]:
        with st.expander("Diagnóstico SVI por vencimento", expanded=False):
            st.dataframe(svi_diagnostics["rows"], use_container_width=True, hide_index=True)
    with st.expander("Pesquisa estatística", expanded=False):
        st.info("PCA, regimes estatísticos e backtests exigem histórico persistente e amostra suficiente. Esta versão mantém replay/deformação apenas das coletas da sessão; não gera sinais operacionais.")
    return volatility_snapshot(asset, interpretation, quality, data["captured_at"])
