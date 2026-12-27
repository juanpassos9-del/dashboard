"""Deterministic, freshness-aware interpretation of the Brazilian DI curve."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
from typing import Any


SHAPE_THRESHOLD_PP = 0.15
REGIME_THRESHOLD_PP = 0.05
MAX_COMPARISON_AGE = timedelta(hours=24)
MIN_COMPARISON_AGE = timedelta(seconds=30)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _valid_rows(contracts: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    rows = []
    for item in contracts or []:
        if not isinstance(item, dict):
            continue
        rate = _finite(item.get("rate"))
        symbol = str(item.get("symbol") or "").strip().upper()
        maturity = str(item.get("maturity_date") or "").strip()
        if rate is None or not symbol or not maturity:
            continue
        try:
            maturity = date.fromisoformat(maturity).isoformat()
        except ValueError:
            continue
        rows.append({**item, "rate": rate, "symbol": symbol, "maturity_date": maturity})
    return sorted(rows, key=lambda row: (row["maturity_date"], row["symbol"]))


def _fresh_rows(contracts: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [row for row in _valid_rows(contracts) if row.get("market_status") == "fresh"]


def capture_di_curve_snapshot(
    contracts: list[dict[str, Any]] | None,
    *,
    observed_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Capture a compact session snapshot using only fresh observed contracts."""
    rows = _fresh_rows(contracts)
    if len(rows) < 2:
        return None

    observed_at = observed_at or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    observed_text = observed_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    quotes = {
        row["symbol"]: {
            "rate": row["rate"],
            "maturity_date": row["maturity_date"],
            "source": str(row.get("source") or "").strip(),
            "source_timestamp": row.get("source_timestamp"),
        }
        for row in rows
    }
    fingerprint = "|".join(
        f"{symbol}:{quote['rate']:.6f}:{quote['source_timestamp'] or ''}:{quote['source']}"
        for symbol, quote in sorted(quotes.items())
    )
    return {"observed_at": observed_text, "fingerprint": fingerprint, "quotes": quotes}


def _segment(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "symbol": row["symbol"],
        "rate": row["rate"],
        "maturity_date": row["maturity_date"],
    }


def _temporal_reading(
    front: dict[str, Any],
    middle: dict[str, Any] | None,
    long: dict[str, Any],
    previous: dict[str, Any] | None,
    now: datetime,
) -> dict[str, Any]:
    empty = {
        "label": "Aguardando histórico comparável",
        "slope_change_pp": None,
        "front_change_pp": None,
        "middle_change_pp": None,
        "long_change_pp": None,
        "elapsed_minutes": None,
        "note": "A leitura de steepening/flattening começa após dois snapshots frescos comparáveis nesta sessão.",
    }
    if not isinstance(previous, dict):
        return empty
    previous_at = _timestamp(previous.get("observed_at"))
    previous_quotes = previous.get("quotes")
    if previous_at is None or not isinstance(previous_quotes, dict):
        return empty
    elapsed = now - previous_at
    if elapsed < MIN_COMPARISON_AGE or elapsed > MAX_COMPARISON_AGE:
        return empty

    current_rows = [front, *([middle] if middle else []), long]
    changes: dict[str, float] = {}
    for row in current_rows:
        prior = previous_quotes.get(row["symbol"])
        if not isinstance(prior, dict):
            continue
        prior_rate = _finite(prior.get("rate"))
        prior_timestamp = _timestamp(prior.get("source_timestamp"))
        current_timestamp = _timestamp(row.get("source_timestamp"))
        prior_source = str(prior.get("source") or "").strip()
        current_source = str(row.get("source") or "").strip()
        if (
            prior_rate is None
            or prior_timestamp is None
            or current_timestamp is None
            or not prior_source
            or prior_source != current_source
            or current_timestamp <= prior_timestamp
        ):
            continue
        changes[row["symbol"]] = row["rate"] - prior_rate

    if front["symbol"] not in changes or long["symbol"] not in changes:
        return empty
    front_change = changes[front["symbol"]]
    long_change = changes[long["symbol"]]
    slope_change = long_change - front_change
    middle_change = changes.get(middle["symbol"]) if middle else None

    if slope_change > REGIME_THRESHOLD_PP:
        if front_change > 0 and long_change > 0:
            label = "Bear steepening · taxas sobem, ponta longa lidera"
        elif front_change < 0 and long_change < 0:
            label = "Bull steepening · taxas caem, ponta curta lidera"
        else:
            label = "Steepening · inclinação abre com movimento misto"
    elif slope_change < -REGIME_THRESHOLD_PP:
        if front_change > 0 and long_change > 0:
            label = "Bear flattening · taxas sobem, ponta curta lidera"
        elif front_change < 0 and long_change < 0:
            label = "Bull flattening · taxas caem, ponta longa lidera"
        else:
            label = "Flattening · inclinação fecha com movimento misto"
    else:
        mean_change = sum(changes.values()) / len(changes)
        if mean_change > REGIME_THRESHOLD_PP:
            label = "Taxas sobem sem mudança relevante da inclinação"
        elif mean_change < -REGIME_THRESHOLD_PP:
            label = "Taxas caem sem mudança relevante da inclinação"
        else:
            label = "Sem deslocamento relevante entre snapshots"

    return {
        "label": label,
        "slope_change_pp": slope_change,
        "front_change_pp": front_change,
        "middle_change_pp": middle_change,
        "long_change_pp": long_change,
        "elapsed_minutes": elapsed.total_seconds() / 60,
        "note": "Comparação entre os mesmos contratos, com horário de negócio crescente e fonte coincidente.",
    }


def analyze_di_curve_intelligence(
    contracts: list[dict[str, Any]] | None,
    *,
    previous_snapshot: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Summarize current DI shape and classify temporal changes conservatively."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    valid_rows = _valid_rows(contracts)
    fresh_rows = [row for row in valid_rows if row.get("market_status") == "fresh"]
    if len(fresh_rows) >= 2:
        rows = fresh_rows
        basis = "fresh" if len(fresh_rows) == len(valid_rows) else "fresh_partial"
    else:
        historical_rows = [row for row in valid_rows if row.get("market_status") != "fresh"]
        rows = historical_rows or fresh_rows
        if any(row.get("market_status") == "stale" for row in rows):
            basis = "last_observed"
        else:
            basis = "unverified"

    source_times = [
        parsed for row in rows
        if (parsed := _timestamp(row.get("source_timestamp"))) is not None
    ]
    latest_source_time = max(source_times) if source_times else None
    oldest_source_time = min(source_times) if source_times else None
    result = {
        "available": bool(rows),
        "basis": basis,
        "fresh_count": len(fresh_rows),
        "observed_count": len(rows),
        "total_count": len(contracts or []),
        "front": _segment(rows[0]) if rows else None,
        "middle": None,
        "long": _segment(rows[-1]) if rows else None,
        "slope_pp": None,
        "shape": "Sem estrutura observável",
        "level_pp": None,
        "curvature_pp": None,
        "minimum": None,
        "maximum": None,
        "latest_source_timestamp": latest_source_time.isoformat() if latest_source_time else None,
        "latest_quote_age_seconds": max(0.0, (now - latest_source_time).total_seconds()) if latest_source_time else None,
        "source_time_span_minutes": (latest_source_time - oldest_source_time).total_seconds() / 60 if latest_source_time and oldest_source_time else None,
        "temporal": {
            "label": "Regime temporal suspenso · sem cotações frescas",
            "slope_change_pp": None,
            "front_change_pp": None,
            "middle_change_pp": None,
            "long_change_pp": None,
            "elapsed_minutes": None,
            "note": "A forma usa os últimos negócios disponíveis; não há base fresca para afirmar steepening ou flattening.",
        },
    }
    if len(rows) < 2:
        return result

    front, long = rows[0], rows[-1]
    middle = None
    if len(rows) >= 3:
        front_date = date.fromisoformat(front["maturity_date"])
        long_date = date.fromisoformat(long["maturity_date"])
        midpoint = front_date + (long_date - front_date) / 2
        middle = min(
            rows[1:-1],
            key=lambda row: abs((date.fromisoformat(row["maturity_date"]) - midpoint).days),
        )
    slope = long["rate"] - front["rate"]
    if slope > SHAPE_THRESHOLD_PP:
        shape = "Ascendente"
    elif slope < -SHAPE_THRESHOLD_PP:
        shape = "Invertida"
    else:
        shape = "Relativamente plana"

    representative_rates = [front["rate"], long["rate"]]
    curvature = None
    if middle is not None:
        representative_rates.append(middle["rate"])
        front_date = datetime.fromisoformat(front["maturity_date"]).date()
        middle_date = datetime.fromisoformat(middle["maturity_date"]).date()
        long_date = datetime.fromisoformat(long["maturity_date"]).date()
        total_days = (long_date - front_date).days
        if total_days > 0:
            fraction = (middle_date - front_date).days / total_days
            expected_middle = front["rate"] + slope * fraction
            curvature = middle["rate"] - expected_middle

    result.update({
        "middle": _segment(middle),
        "slope_pp": slope,
        "shape": shape,
        "level_pp": sum(representative_rates) / len(representative_rates),
        "curvature_pp": curvature,
        "minimum": _segment(min(rows, key=lambda row: row["rate"])),
        "maximum": _segment(max(rows, key=lambda row: row["rate"])),
        "temporal": (
            _temporal_reading(fresh_rows[0], fresh_rows[len(fresh_rows) // 2] if len(fresh_rows) >= 3 else None, fresh_rows[-1], previous_snapshot, now)
            if len(fresh_rows) >= 2 else result["temporal"]
        ),
    })
    return result
