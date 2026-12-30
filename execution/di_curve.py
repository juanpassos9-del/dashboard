"""Shared helpers for the Brazilian DI futures curve."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any
from zoneinfo import ZoneInfo


DI_SYMBOL_RE = re.compile(r"^DI1[A-Z]\d{2,4}$", re.IGNORECASE)
DI_MAX_AGE_SECONDS = 30 * 60
BR_TZ = ZoneInfo("America/Sao_Paulo")


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _maturity_date(item: dict[str, Any]) -> date | None:
    raw_timestamp = item.get("maturity_timestamp")
    if raw_timestamp is not None:
        timestamp = _finite_number(raw_timestamp)
        if timestamp is not None:
            if timestamp > 100_000_000_000:
                timestamp /= 1000
            try:
                return datetime.fromtimestamp(timestamp, timezone.utc).date()
            except (OverflowError, OSError, ValueError):
                pass

    raw_date = item.get("maturity")
    if isinstance(raw_date, dict):
        raw_date = raw_date.get("display")
    if not raw_date:
        return None
    text = str(raw_date).strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _market_age_seconds(item: dict[str, Any], now: datetime) -> float | None:
    if str(item.get("timestamp_type") or "").lower() == "retrieved_at":
        return _finite_number(item.get("market_delay_seconds"))

    timestamp = item.get("source_timestamp")
    if timestamp:
        try:
            parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=BR_TZ)
            return max(0.0, (now - parsed.astimezone(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return _finite_number(item.get("age_seconds"))


def _raw_di_rows(source: Any) -> list[dict[str, Any]]:
    if not isinstance(source, dict):
        return []

    for key in ("contracts", "di_curve"):
        rows = source.get(key)
        if isinstance(rows, list) and rows:
            return [row for row in rows if isinstance(row, dict)]

    metadata_curve = ((source.get("metadata") or {}).get("di_futuro_br") or {}).get("curve_contracts")
    if isinstance(metadata_curve, list) and metadata_curve:
        return [row for row in metadata_curve if isinstance(row, dict)]

    principals = source.get("principais")
    if isinstance(principals, list) and principals:
        return [row for row in principals if isinstance(row, dict)]

    categories = source.get("categories")
    if isinstance(categories, dict):
        for category, rows in categories.items():
            if "DI FUTURO" in str(category).upper() and isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
    return []


def extract_di_contracts(
    source: Any,
    *,
    now: datetime | None = None,
    as_of: date | None = None,
    max_age_seconds: float = DI_MAX_AGE_SECONDS,
) -> list[dict[str, Any]]:
    """Return valid, unique, maturity-sorted DI rows with explicit freshness."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    as_of = as_of or now.astimezone(BR_TZ).date()

    by_symbol: dict[str, dict[str, Any]] = {}
    for raw in _raw_di_rows(source):
        symbol = str(raw.get("symbol") or raw.get("contract") or "").strip().upper()
        rate = _finite_number(raw.get("rate", raw.get("price")))
        maturity = _maturity_date(raw)
        if not DI_SYMBOL_RE.fullmatch(symbol) or rate is None or (maturity and maturity < as_of):
            continue

        age = _market_age_seconds(raw, now)
        row = dict(raw)
        row.update({
            "symbol": symbol,
            "rate": rate,
            "price": _finite_number(raw.get("price")) if raw.get("price") is not None else rate,
            "maturity_date": maturity.isoformat() if maturity else None,
            "market_age_seconds": age,
            "market_status": "unknown" if age is None else "stale" if age > max_age_seconds else "fresh",
            "quote_class": "di",
            "max_age_seconds": max_age_seconds,
        })
        previous = by_symbol.get(symbol)
        if previous is None or str(row.get("source_timestamp") or "") >= str(previous.get("source_timestamp") or ""):
            by_symbol[symbol] = row

    return sorted(
        by_symbol.values(),
        key=lambda row: (row.get("maturity_date") or "9999-12-31", row["symbol"]),
    )


def di_curve_representatives(contracts: list[dict[str, Any]], *, fresh_only: bool = False) -> dict[str, dict[str, Any]]:
    """Pick maturity-based front, middle and long reference contracts."""
    rows = [row for row in contracts if row.get("market_status") == "fresh"] if fresh_only else list(contracts)
    if not rows:
        return {}
    indexes = {"front": 0, "middle": len(rows) // 2, "long": len(rows) - 1}
    return {name: rows[index] for name, index in indexes.items()}


def make_di_curve_history_snapshot(
    source: Any,
    *,
    captured_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Compact the fresh DI observations in a market snapshot for daily history."""
    captured_at = captured_at or datetime.now(timezone.utc)
    if captured_at.tzinfo is None:
        captured_at = captured_at.replace(tzinfo=timezone.utc)
    captured_at = captured_at.astimezone(timezone.utc)
    contracts = extract_di_contracts(source, now=captured_at)
    fresh = [
        {
            "symbol": row["symbol"],
            "maturity_date": row.get("maturity_date"),
            "rate": row["rate"],
            "source_timestamp": row.get("source_timestamp"),
        }
        for row in contracts
        if row.get("market_status") == "fresh"
    ]
    if not fresh:
        return None
    metadata = source.get("metadata") if isinstance(source, dict) else {}
    di_metadata = (metadata or {}).get("di_futuro_br") or {}
    return {
        "date": captured_at.astimezone(BR_TZ).date().isoformat(),
        "captured_at": captured_at.isoformat(),
        "source": di_metadata.get("source") or "InfoMoney DI",
        "contracts": fresh,
    }


def merge_di_curve_history(
    history: Any,
    snapshot: dict[str, Any],
    *,
    retention_days: int = 45,
) -> dict[str, Any]:
    """Keep the newest valid curve snapshot for each local trading date."""
    existing = history.get("snapshots", []) if isinstance(history, dict) else []
    by_date: dict[str, dict[str, Any]] = {}
    for item in existing if isinstance(existing, list) else []:
        if not isinstance(item, dict) or not item.get("date") or not isinstance(item.get("contracts"), list):
            continue
        try:
            date.fromisoformat(str(item["date"]))
        except ValueError:
            continue
        day_key = str(item["date"])
        previous = by_date.get(day_key)
        if previous is None or str(item.get("captured_at") or "") >= str(previous.get("captured_at") or ""):
            by_date[day_key] = item
    day = str(snapshot.get("date") or "")
    if day:
        previous = by_date.get(day)
        if previous is None or str(snapshot.get("captured_at") or "") >= str(previous.get("captured_at") or ""):
            by_date[day] = snapshot
    if by_date:
        latest_day = max(date.fromisoformat(key) for key in by_date)
        cutoff = latest_day - timedelta(days=max(1, retention_days))
        by_date = {key: value for key, value in by_date.items() if date.fromisoformat(key) >= cutoff}
    return {
        "schema_version": "di_curve_history_v1",
        "updated_at": snapshot.get("captured_at"),
        "snapshots": [by_date[key] for key in sorted(by_date)],
    }


def di_curve_history_references(
    history: Any,
    *,
    as_of: date,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the latest prior trading day and latest snapshot from the prior ISO week."""
    snapshots = history.get("snapshots", []) if isinstance(history, dict) else []
    parsed: list[tuple[date, dict[str, Any]]] = []
    for item in snapshots if isinstance(snapshots, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("contracts"), list):
            continue
        try:
            parsed.append((date.fromisoformat(str(item.get("date"))), item))
        except (TypeError, ValueError):
            continue

    prior_day = [item for day, item in parsed if day < as_of]
    current_week_start = as_of - timedelta(days=as_of.weekday())
    previous_week_start = current_week_start - timedelta(days=7)
    previous_week_end = current_week_start - timedelta(days=1)
    prior_week = [item for day, item in parsed if previous_week_start <= day <= previous_week_end]
    return (
        max(prior_day, key=lambda item: str(item.get("date"))) if prior_day else None,
        max(prior_week, key=lambda item: str(item.get("date"))) if prior_week else None,
    )
