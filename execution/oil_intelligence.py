"""Free, source-attributed oil fundamentals from the EIA Open Data API."""

from __future__ import annotations

from datetime import date, datetime, timezone
import math
import statistics
from typing import Any

import requests


EIA_API_ROOT = "https://api.eia.gov/v2"
EIA_SERIES = {
    "crude_stocks": ("petroleum/stoc/wstk", "WCESTUS1", "Petróleo bruto comercial (ex-SPR)", "mil barris"),
    "spr_stocks": ("petroleum/stoc/wstk", "WCSSTUS1", "Reserva Estratégica (SPR)", "mil barris"),
    "gasoline_stocks": ("petroleum/stoc/wstk", "WGTSTUS1", "Gasolina", "mil barris"),
    "distillate_stocks": ("petroleum/stoc/wstk", "WDISTUS1", "Destilados", "mil barris"),
    "crude_production": ("petroleum/sum/sndw", "WCRFPUS2", "Produção de petróleo bruto", "mil barris/dia"),
    "crude_imports": ("petroleum/sum/sndw", "WCRIMUS2", "Importações de petróleo bruto", "mil barris/dia"),
    "crude_exports": ("petroleum/sum/sndw", "WCREXUS2", "Exportações de petróleo bruto", "mil barris/dia"),
    "product_supplied": ("petroleum/sum/sndw", "WRPUPUS2", "Produtos fornecidos (proxy de demanda)", "mil barris/dia"),
    "refinery_utilization": ("petroleum/pnp/wiup", "WPULEUS3", "Utilização das refinarias", "%"),
}


def _parse_period(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _request_series(api_key: str, route: str, series_ids: str | list[str], length: int = 520) -> dict[str, list[dict[str, Any]]]:
    requested_ids = [series_ids] if isinstance(series_ids, str) else list(series_ids)
    response = requests.get(
        f"{EIA_API_ROOT}/{route}/data/",
        params={
            "api_key": api_key,
            "frequency": "weekly",
            "data[0]": "value",
            "facets[series][]": requested_ids,
            "sort[0][column]": "period",
            "sort[0][direction]": "desc",
            "length": min(max(int(length), 1), 5000),
        },
        timeout=15,
        headers={"User-Agent": "TTS-Dashboard/1.0 (oil fundamentals)"},
    )
    response.raise_for_status()
    body = response.json()
    rows = ((body.get("response") or {}).get("data") or []) if isinstance(body, dict) else []
    normalized: dict[str, list[dict[str, Any]]] = {series_id: [] for series_id in requested_ids}
    for row in rows:
        if not isinstance(row, dict):
            continue
        period = _parse_period(row.get("period"))
        value = _finite_number(row.get("value"))
        series_id = str(row.get("series") or row.get("series_id") or "")
        if not series_id and len(requested_ids) == 1:
            series_id = requested_ids[0]
        if period and value is not None:
            normalized.setdefault(series_id, []).append({"period": period.isoformat(), "value": value, "units": row.get("units")})
    for series_rows in normalized.values():
        series_rows.sort(key=lambda item: item["period"], reverse=True)
    return normalized


def _nearby_iso_week(period: date, reference: date) -> bool:
    week = period.isocalendar().week
    target = reference.isocalendar().week
    difference = abs(week - target)
    return min(difference, 52 - difference) <= 1


def _series_metrics(rows: list[dict[str, Any]], seasonal: bool = True) -> dict[str, Any]:
    valid = []
    for row in rows:
        parsed = _parse_period(row.get("period"))
        value = _finite_number(row.get("value"))
        if parsed and value is not None:
            valid.append((parsed, value))
    valid.sort(key=lambda item: item[0])
    if not valid:
        return {"available": False, "observations": 0}

    latest_date, latest = valid[-1]
    previous = valid[-2][1] if len(valid) > 1 else None
    seasonal_by_year: dict[int, tuple[int, float]] = {}
    if seasonal:
        target_week = latest_date.isocalendar().week
        for period, value in valid[:-1]:
            if period.year >= latest_date.year or (latest_date - period).days > 366 * 6:
                continue
            if not _nearby_iso_week(period, latest_date):
                continue
            week_distance = abs(period.isocalendar().week - target_week)
            week_distance = min(week_distance, abs(52 - week_distance), abs(53 - week_distance))
            prior = seasonal_by_year.get(period.year)
            if prior is None or week_distance < prior[0]:
                seasonal_by_year[period.year] = (week_distance, value)
    seasonal_values = [seasonal_by_year[year][1] for year in sorted(seasonal_by_year)[-5:]]
    seasonal_median = statistics.median(seasonal_values) if len(seasonal_values) >= 3 else None
    seasonal_std = statistics.stdev(seasonal_values) if len(seasonal_values) >= 4 else None
    seasonal_z = (latest - seasonal_median) / seasonal_std if seasonal_median is not None and seasonal_std and seasonal_std > 0 else None
    return {
        "available": True,
        "latest": latest,
        "latest_period": latest_date.isoformat(),
        "previous": previous,
        "weekly_change": latest - previous if previous is not None else None,
        "seasonal_median": seasonal_median,
        "seasonal_deviation_pct": ((latest / seasonal_median) - 1) * 100 if seasonal_median not in (None, 0) else None,
        "seasonal_z": seasonal_z,
        "seasonal_observations": len(seasonal_values),
        "observations": len(valid),
    }


def _mean_recent(rows: list[dict[str, Any]], count: int) -> float | None:
    values = [_finite_number(row.get("value")) for row in rows[:count]]
    clean = [value for value in values if value is not None]
    return statistics.mean(clean) if len(clean) == count else None


def extract_oil_asset_quotes(global_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Select Brent/WTI futures from the shared market snapshot, not ETF proxies."""
    payload = global_data if isinstance(global_data, dict) else {}
    categories = payload.get("categories", payload)
    if not isinstance(categories, dict):
        return {}
    assets = [
        row
        for rows in categories.values() if isinstance(rows, list)
        for row in rows if isinstance(row, dict)
    ]
    aliases = {
        "Brent": {"BZ=F", "BRENT", "BRENT OIL", "UKOIL", "TVC:UKOIL", "NYMEX:BZ1!"},
        "WTI": {"CL=F", "WTI", "WTI OIL", "USOIL", "TVC:USOIL", "NYMEX:CL1!"},
    }
    output: dict[str, dict[str, Any]] = {}
    for label, symbols in aliases.items():
        normalized = {symbol.upper() for symbol in symbols}
        quote = next((
            row for row in assets
            if any(
                str(row.get(field) or "").strip().upper() in normalized
                for field in ("symbol", "ticker", "name", "source_symbol", "display_symbol")
            ) and (_finite_number(row.get("price", row.get("last"))) or 0) > 0
        ), None)
        if quote is not None:
            output[label] = quote
    return output


def build_supply_pressure(series_rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Build a transparent heuristic score; positive means tighter fundamentals."""
    metrics = {name: _series_metrics(series_rows.get(name) or []) for name in EIA_SERIES}
    components: list[dict[str, Any]] = []

    for key, weight, label in (
        ("crude_stocks", 16.0, "Estoques de petróleo bruto vs sazonalidade"),
        ("gasoline_stocks", 7.0, "Estoques de gasolina vs sazonalidade"),
        ("distillate_stocks", 7.0, "Estoques de destilados vs sazonalidade"),
    ):
        z_score = metrics[key].get("seasonal_z")
        if z_score is not None:
            contribution = max(-25.0, min(25.0, -float(z_score) * weight))
            components.append({"key": key, "label": label, "score": contribution, "basis": f"z sazonal {float(z_score):+.2f}"})

    crude_rows = series_rows.get("crude_stocks") or []
    crude_delta = metrics["crude_stocks"].get("weekly_change")
    ascending_crude = sorted(
        [(date.fromisoformat(row["period"]), float(row["value"])) for row in crude_rows if row.get("period") and _finite_number(row.get("value")) is not None],
        key=lambda item: item[0],
    )
    historical_changes = [current - previous for (_, previous), (_, current) in zip(ascending_crude[:-1], ascending_crude[1:])][-52:]
    if crude_delta is not None and len(historical_changes) >= 12:
        change_std = statistics.stdev(historical_changes)
        if change_std > 0:
            contribution = max(-15.0, min(15.0, (-float(crude_delta) / change_std) * 5.0))
            components.append({"key": "crude_draw", "label": "Variação semanal do petróleo bruto", "score": contribution, "basis": f"{float(crude_delta):+,.0f} mil barris"})

    for key, count, weight, label, sign in (
        ("crude_production", 13, 3.0, "Produção vs média de 13 semanas", -1.0),
        ("product_supplied", 4, 4.0, "Produtos fornecidos vs média de 4 semanas", 1.0),
    ):
        rows = series_rows.get(key) or []
        latest = metrics[key].get("latest")
        baseline = _mean_recent(rows[1:], count)
        if latest is not None and baseline not in (None, 0):
            deviation_pct = (float(latest) / baseline - 1.0) * 100.0
            contribution = max(-20.0, min(20.0, sign * deviation_pct * weight))
            components.append({"key": key, "label": label, "score": contribution, "basis": f"{deviation_pct:+.2f}% da média"})

    minimum_core = {"crude_stocks", "crude_production", "product_supplied"}
    available_core = {key for key in minimum_core if metrics[key].get("available")}
    ready = len(available_core) == len(minimum_core) and len(components) >= 3
    score = max(-100.0, min(100.0, sum(float(item["score"]) for item in components))) if ready else None
    if score is None:
        regime = "Cobertura insuficiente"
    elif score >= 20:
        regime = "Fundamentos mais apertados"
    elif score <= -20:
        regime = "Oferta relativamente folgada"
    else:
        regime = "Fundamentos mistos / neutros"
    return {"available": ready, "score": score, "regime": regime, "components": components, "metrics": metrics}


def fetch_oil_fundamentals(api_key: str, history_length: int = 520) -> dict[str, Any]:
    """Fetch EIA weekly series; partial provider failures stay visible, never filled."""
    key = (api_key or "").strip()
    if not key:
        return {
            "status": "missing_key",
            "message": "Configure uma chave gratuita da EIA para habilitar fundamentos semanais.",
            "source": "EIA Open Data API v2",
            "series": {},
            "fetched_at": None,
        }

    series_rows: dict[str, list[dict[str, Any]]] = {}
    failures = []
    route_groups: dict[str, list[tuple[str, str]]] = {}
    for key_name, (route, series_id, _label, _unit) in EIA_SERIES.items():
        route_groups.setdefault(route, []).append((key_name, series_id))
    for route, route_series in route_groups.items():
        series_ids = [series_id for _key_name, series_id in route_series]
        try:
            response_rows = _request_series(key, route, series_ids, history_length)
            for key_name, series_id in route_series:
                rows = response_rows.get(series_id) or []
                if rows:
                    series_rows[key_name] = rows
                else:
                    failures.append(f"{series_id}: sem observações na rota {route}")
        except Exception as exc:
            failures.extend(f"{series_id}: {type(exc).__name__}" for series_id in series_ids)

    pressure = build_supply_pressure(series_rows)
    latest_periods = [row[0]["period"] for row in series_rows.values() if row]
    return {
        "status": "ok" if len(series_rows) == len(EIA_SERIES) else "partial" if series_rows else "error",
        "source": "EIA Open Data API v2",
        "series": series_rows,
        "series_labels": {key_name: {"label": label, "unit": unit, "series_id": series_id} for key_name, (_route, series_id, label, unit) in EIA_SERIES.items()},
        "pressure": pressure,
        "latest_period": max(latest_periods) if latest_periods else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "failures": failures,
        "quality_note": "Séries semanais; product supplied é proxy de demanda. O score é heurístico e não é sinal operacional.",
    }

