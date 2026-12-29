"""On-demand access to selected official BLS monthly series."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import requests


BLS_ENDPOINT = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
BLS_SERIES: dict[str, dict[str, str]] = {
    "CUSR0000SA0": {
        "name": "Inflação ao consumidor (CPI-U)",
        "unit": "Índice",
        "change_kind": "percent",
    },
    "CUSR0000SA0L1E": {
        "name": "Inflação subjacente (CPI, sem alimentos e energia)",
        "unit": "Índice",
        "change_kind": "percent",
    },
    "WPUFD4": {
        "name": "Preços ao produtor (PPI, demanda final)",
        "unit": "Índice",
        "change_kind": "percent",
    },
    "LNS14000000": {
        "name": "Desemprego nos EUA",
        "unit": "% da força de trabalho",
        "change_kind": "percentage_points",
    },
    "CES0000000001": {
        "name": "Emprego não agrícola (payrolls)",
        "unit": "mil empregos",
        "change_kind": "level_thousands",
    },
    "CES0500000003": {
        "name": "Salário médio por hora (setor privado)",
        "unit": "US$/hora",
        "change_kind": "percent",
    },
}


def fetch_bls_series(*, end_year: int | None = None, timeout: float = 20) -> dict[str, Any]:
    """Fetch the selected series in one unregistered BLS API request (up to 10 years)."""
    end_year = end_year or datetime.now(timezone.utc).year
    response = requests.post(
        BLS_ENDPOINT,
        json={
            "seriesid": list(BLS_SERIES),
            "startyear": str(end_year - 9),
            "endyear": str(end_year),
        },
        headers={"User-Agent": "TTS-Dashboard/1.0"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def _period_index(year: int, period: str) -> int | None:
    if not period.startswith("M") or not period[1:].isdigit():
        return None
    month = int(period[1:])
    if not 1 <= month <= 12:
        return None
    return year * 12 + month


def _number(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def build_bls_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize BLS observations and calculate transparent monthly/annual changes."""
    if payload.get("status") != "REQUEST_SUCCEEDED":
        message = "; ".join(str(item) for item in payload.get("message", []))
        raise ValueError(f"BLS não confirmou a consulta: {message or payload.get('status', 'resposta inválida')}")

    result = payload.get("Results") or {}
    raw_series = result.get("series") or []
    by_id = {str(item.get("seriesID")): item for item in raw_series if item.get("seriesID")}
    normalized: list[dict[str, Any]] = []
    missing: list[str] = []

    for series_id, metadata in BLS_SERIES.items():
        item = by_id.get(series_id)
        if not item:
            missing.append(series_id)
            continue

        observations: list[dict[str, Any]] = []
        for row in item.get("data") or []:
            year = int(row.get("year"))
            period = str(row.get("period", ""))
            period_idx = _period_index(year, period)
            value = _number(row.get("value"))
            if period_idx is None or value is None:
                continue
            observations.append({
                "year": year,
                "period": period,
                "period_index": period_idx,
                "date": f"{year}-{int(period[1:]):02d}",
                "period_name": str(row.get("periodName") or period),
                "value": value,
            })

        observations.sort(key=lambda observation: observation["period_index"])
        if not observations:
            missing.append(series_id)
            continue

        latest = observations[-1]
        previous = observations[-2] if len(observations) > 1 else None
        year_ago = next(
            (row for row in reversed(observations[:-1]) if row["period_index"] == latest["period_index"] - 12),
            None,
        )
        change_kind = metadata["change_kind"]

        def calculate_change(reference: dict[str, Any] | None) -> float | None:
            if reference is None:
                return None
            delta = latest["value"] - reference["value"]
            if change_kind == "percent":
                if reference["value"] == 0:
                    return None
                return delta / reference["value"] * 100
            return delta

        normalized.append({
            "series_id": series_id,
            "name": metadata["name"],
            "unit": metadata["unit"],
            "change_kind": change_kind,
            "latest": latest["value"],
            "period": latest["date"],
            "period_name": latest["period_name"],
            "month_change": calculate_change(previous),
            "year_change": calculate_change(year_ago),
            "observations": observations,
        })

    if not normalized:
        raise ValueError("BLS não retornou observações mensais válidas para as séries selecionadas.")

    return {
        "source": "U.S. Bureau of Labor Statistics (BLS)",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "series": normalized,
        "missing_series": missing,
    }
