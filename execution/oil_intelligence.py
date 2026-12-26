"""Free, source-attributed oil fundamentals from the official EIA WPSR bulk file."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import BytesIO
import math
import statistics
from typing import Any

import requests


EIA_WPSR_BULK_URL = "https://ir.eia.gov/wpsr/psw02.2.xlsx"
EIA_WPSR_SOURCE = "EIA Weekly Petroleum Status Report · arquivo XLSX oficial"
HORMUZ_REFERENCE = {
    "flow_million_bpd": 20.9,
    "period": "1H 2025",
    "global_consumption_pct": 20.0,
    "source_url": "https://www.eia.gov/international/content/analysis/special_topics/World_Oil_Transit_Chokepoints/",
}


@dataclass(frozen=True)
class EIASeries:
    series_id: str
    label: str
    unit: str


EIA_SERIES = {
    "crude_stocks": EIASeries("WCESTUS1", "Petróleo bruto comercial (ex-SPR)", "mil barris"),
    "spr_stocks": EIASeries("WCSSTUS1", "Reserva Estratégica (SPR)", "mil barris"),
    "gasoline_stocks": EIASeries("WGTSTUS1", "Gasolina", "mil barris"),
    "distillate_stocks": EIASeries("WDISTUS1", "Destilados", "mil barris"),
    "crude_production": EIASeries("WCRFPUS2", "Produção de petróleo bruto", "mil barris/dia"),
    "crude_imports": EIASeries("WCRIMUS2", "Importações de petróleo bruto", "mil barris/dia"),
    "crude_exports": EIASeries("WCREXUS2", "Exportações de petróleo bruto", "mil barris/dia"),
    "product_supplied": EIASeries("WRPUPUS2", "Produtos fornecidos (proxy de demanda)", "mil barris/dia"),
    "refinery_utilization": EIASeries("WPULEUS3", "Utilização das refinarias", "%"),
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


def _read_wpsr_workbook(content: bytes, history_length: int = 520) -> dict[str, list[dict[str, Any]]]:
    """Read weekly national series from WPSR tabs, excluding the 4-week tabs."""
    from openpyxl import load_workbook

    limit = min(max(int(history_length), 1), 5000)
    wanted = {series.series_id: key for key, series in EIA_SERIES.items()}
    normalized: dict[str, list[dict[str, Any]]] = {key: [] for key in EIA_SERIES}
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        for sheet_number in range(1, 12):
            sheet_name = f"Data {sheet_number}"
            if sheet_name not in workbook.sheetnames:
                continue
            sheet = workbook[sheet_name]
            header = next(sheet.iter_rows(min_row=2, max_row=2, values_only=True), ())
            columns = {
                column_index: wanted[str(value).strip()]
                for column_index, value in enumerate(header)
                if str(value).strip() in wanted
            }
            if not columns:
                continue
            last_column = max(columns) + 1
            for row in sheet.iter_rows(min_row=4, max_col=last_column, values_only=True):
                period = _parse_period(row[0] if row else None)
                if period is None:
                    continue
                for column_index, key in columns.items():
                    if column_index >= len(row):
                        continue
                    value = _finite_number(row[column_index])
                    if value is not None:
                        normalized[key].append({"period": period.isoformat(), "value": value})
    finally:
        workbook.close()

    for rows in normalized.values():
        rows.sort(key=lambda item: item["period"], reverse=True)
        del rows[limit:]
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


def build_oil_market_quant(
    fundamentals: dict[str, Any] | None,
    hormuz_context: dict[str, Any] | None = None,
    price_context: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create an explainable weekly oil-balance bias; AIS is a separate risk overlay."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    series_rows = (fundamentals or {}).get("series") or {}
    metrics = {key: _series_metrics(series_rows.get(key) or []) for key in EIA_SERIES}
    components: list[dict[str, Any]] = []

    def add_component(key: str, label: str, signal: float | None, scale: float, weight: float, basis: str) -> None:
        signal = _finite_number(signal)
        if signal is None or scale <= 0:
            return
        points = max(-weight, min(weight, (signal / scale) * weight))
        components.append({
            "key": key,
            "driver": label,
            "points": round(points, 1),
            "weight": weight,
            "basis": basis,
            "direction": "altista" if points > 0.5 else "baixista" if points < -0.5 else "neutra",
        })

    for key, label, weight in (
        ("crude_stocks", "Estoques de petróleo bruto vs sazonal", 25.0),
        ("gasoline_stocks", "Estoques de gasolina vs sazonal", 8.0),
        ("distillate_stocks", "Estoques de destilados vs sazonal", 7.0),
    ):
        z_score = metrics[key].get("seasonal_z")
        if z_score is not None:
            add_component(key, label, -float(z_score), 2.5, weight, f"z sazonal {float(z_score):+.2f}")

    crude = sorted(
        [(date.fromisoformat(row["period"]), float(row["value"])) for row in series_rows.get("crude_stocks", [])
         if row.get("period") and _finite_number(row.get("value")) is not None],
        key=lambda item: item[0],
    )
    if len(crude) >= 14:
        current_change = crude[-1][1] - crude[-2][1]
        historical_changes = [current - previous for (_, previous), (_, current) in zip(crude[:-1], crude[1:])][-53:-1]
        if len(historical_changes) >= 12:
            change_std = statistics.stdev(historical_changes)
            if change_std > 0:
                change_z = current_change / change_std
                add_component(
                    "crude_weekly_change", "Variação semanal dos estoques de petróleo", -change_z, 2.5, 15.0,
                    f"{current_change:+,.0f} mil barris; z {change_z:+.2f}",
                )

    production_rows = series_rows.get("crude_production") or []
    production_baseline = _mean_recent(production_rows[1:], 13)
    production_latest = metrics["crude_production"].get("latest")
    if production_latest is not None and production_baseline not in (None, 0):
        deviation_pct = (float(production_latest) / production_baseline - 1.0) * 100.0
        add_component(
            "crude_production", "Produção de petróleo vs média de 13 semanas", -deviation_pct, 8.0, 15.0,
            f"{deviation_pct:+.2f}% vs média",
        )

    imports_by_period = {row["period"]: _finite_number(row.get("value")) for row in series_rows.get("crude_imports", []) if row.get("period")}
    exports_by_period = {row["period"]: _finite_number(row.get("value")) for row in series_rows.get("crude_exports", []) if row.get("period")}
    net_trade = sorted(
        [(period, imports_by_period[period] - exports_by_period[period])
         for period in imports_by_period.keys() & exports_by_period.keys()
         if imports_by_period[period] is not None and exports_by_period[period] is not None],
        reverse=True,
    )
    if len(net_trade) >= 14:
        baseline_net = statistics.mean(value for _, value in net_trade[1:14])
        current_net = net_trade[0][1]
        denominator = max(abs(baseline_net), 1.0)
        deviation_pct = ((current_net - baseline_net) / denominator) * 100.0
        add_component(
            "net_crude_imports", "Importação líquida de petróleo", -deviation_pct, 25.0, 10.0,
            f"{deviation_pct:+.2f}% vs média anterior de 13 semanas",
        )

    demand_rows = series_rows.get("product_supplied") or []
    demand_baseline = _mean_recent(demand_rows[1:], 4)
    demand_latest = metrics["product_supplied"].get("latest")
    if demand_latest is not None and demand_baseline not in (None, 0):
        deviation_pct = (float(demand_latest) / demand_baseline - 1.0) * 100.0
        add_component(
            "product_supplied", "Produtos fornecidos · proxy de demanda", deviation_pct, 8.0, 15.0,
            f"{deviation_pct:+.2f}% vs média anterior de 4 semanas",
        )

    refinery_rows = series_rows.get("refinery_utilization") or []
    refinery_baseline = _mean_recent(refinery_rows[1:], 13)
    refinery_latest = metrics["refinery_utilization"].get("latest")
    if refinery_latest is not None and refinery_baseline is not None:
        change_pp = float(refinery_latest) - refinery_baseline
        add_component(
            "refinery_utilization", "Utilização das refinarias", change_pp, 5.0, 5.0,
            f"{change_pp:+.2f} p.p. vs média anterior de 13 semanas",
        )

    available_weight = sum(item["weight"] for item in components)
    raw_score = sum(item["points"] for item in components)
    score = round(max(-100.0, min(100.0, raw_score / available_weight * 100.0)), 1) if available_weight else None
    latest_periods = [row[0]["period"] for row in series_rows.values() if row]
    latest_period = (fundamentals or {}).get("latest_period") or (max(latest_periods) if latest_periods else None)
    age_days = None
    if latest_period:
        try:
            age_days = max(0, (now.date() - date.fromisoformat(str(latest_period)[:10])).days)
        except ValueError:
            age_days = None
    freshness = "unknown" if age_days is None else "fresh" if age_days <= 10 else "aging" if age_days <= 17 else "stale"
    freshness_factor = {"fresh": 1.0, "aging": 0.7, "stale": 0.25, "unknown": 0.4}[freshness]
    coverage = round(available_weight)
    confidence = round(coverage * freshness_factor)
    available = len(components) >= 3 and available_weight >= 40.0 and freshness != "stale"
    if not available:
        label = "Dados insuficientes" if freshness != "stale" else "Dados EIA desatualizados"
        direction = "unknown"
    elif score >= 20:
        label, direction = "Viés fundamental altista", "bullish"
    elif score <= -20:
        label, direction = "Viés fundamental baixista", "bearish"
    else:
        label, direction = "Balanço misto / neutro", "neutral"

    price_rows = [
        item for item in (price_context or {}).values()
        if isinstance(item, dict) and item.get("fresh") is True and _finite_number(item.get("change_pct")) is not None
    ]
    price_confirmation = "Sem cotação fresca para confirmação"
    if price_rows:
        average_change = statistics.mean(float(item["change_pct"]) for item in price_rows)
        if direction == "bullish" and average_change >= 0.15:
            price_confirmation = f"Preço confirma o viés · variação média {average_change:+.2f}%"
        elif direction == "bearish" and average_change <= -0.15:
            price_confirmation = f"Preço confirma o viés · variação média {average_change:+.2f}%"
        elif direction == "bullish" and average_change <= -0.15:
            price_confirmation = f"Divergência: preço cai {average_change:.2f}% contra o viés fundamental"
        elif direction == "bearish" and average_change >= 0.15:
            price_confirmation = f"Divergência: preço sobe {average_change:+.2f}% contra o viés fundamental"
        else:
            price_confirmation = f"Preço sem confirmação clara · variação média {average_change:+.2f}%"

    hormuz = {
        "reference": HORMUZ_REFERENCE,
        "context": "AIS é uma amostra de posições; não mede carga, barris transportados ou fechamento do estreito.",
        "included_in_directional_score": False,
    }
    if hormuz_context:
        hormuz.update(hormuz_context)
    return {
        "available": available,
        "score": score,
        "label": label,
        "direction": direction,
        "coverage_pct": coverage,
        "confidence_score": confidence,
        "confidence_label": "cobertura × atualidade (não é probabilidade)",
        "latest_period": latest_period,
        "age_days": age_days,
        "freshness": freshness,
        "components": sorted(components, key=lambda item: abs(item["points"]), reverse=True),
        "price_confirmation": price_confirmation,
        "hormuz": hormuz,
        "method_note": "Score semanal heurístico, normalizado para -100 a +100. Não é previsão nem sinal operacional. AIS de Ormuz é contexto separado e não altera o score.",
    }


def fetch_oil_fundamentals(history_length: int = 520) -> dict[str, Any]:
    """Fetch weekly EIA fundamentals from its public bulk XLSX, with no API key."""
    failures: list[str] = []
    try:
        response = requests.get(
            EIA_WPSR_BULK_URL,
            timeout=45,
            headers={"User-Agent": "TTS-Dashboard/1.0 (EIA WPSR bulk data)"},
        )
        response.raise_for_status()
        series_rows = _read_wpsr_workbook(response.content, history_length)
    except Exception as exc:
        return {
            "status": "error",
            "source": EIA_WPSR_SOURCE,
            "series": {},
            "pressure": {"available": False},
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "failures": [f"EIA WPSR bulk: {type(exc).__name__}"],
            "quality_note": "Coleta semanal oficial. Nenhum valor foi estimado ou preenchido.",
        }

    for key_name, series in EIA_SERIES.items():
        if not series_rows.get(key_name):
            failures.append(f"{series.series_id}: sem observações no WPSR XLSX")
    pressure = build_supply_pressure(series_rows)
    latest_periods = [row[0]["period"] for row in series_rows.values() if row]
    available_series = sum(bool(rows) for rows in series_rows.values())
    return {
        "status": "ok" if available_series == len(EIA_SERIES) else "partial" if available_series else "error",
        "source": EIA_WPSR_SOURCE,
        "series": series_rows,
        "series_labels": {
            key_name: {"label": series.label, "unit": series.unit, "series_id": series.series_id}
            for key_name, series in EIA_SERIES.items()
        },
        "pressure": pressure,
        "latest_period": max(latest_periods) if latest_periods else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "failures": failures,
        "quality_note": "Séries semanais oficiais da EIA; product supplied é proxy de demanda. O score é heurístico e não é sinal operacional.",
    }

