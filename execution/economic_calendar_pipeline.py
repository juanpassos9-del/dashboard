"""Build a resilient US/Brazil economic-calendar snapshot for the dashboard."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from execution.economic_calendar_history import merge_calendar_history
from execution.summary_calendar import summary_calendar_event_id


BR_TZ = ZoneInfo("America/Sao_Paulo")
SUPPORTED_CURRENCIES = {"USD", "BRL"}


def _as_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _event_currency(event: dict[str, Any]) -> str:
    return str(event.get("currency") or event.get("country") or "").strip().upper()


def _calendar_rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("events") or value.get("value") or []
    return [dict(row) for row in value or [] if isinstance(row, dict)] if isinstance(value, list) else []


def _sort_key(event: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(event.get("date") or "9999-12-31")[:10],
        str(event.get("time") or "99:99")[:5],
        _event_currency(event),
        str(event.get("event") or "").casefold(),
    )


def merge_calendar_snapshot_events(events: list[dict[str, Any]], refreshed_at: str) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    indices: dict[str, int] = {}
    placeholders = {"", "---", "--", "—", "-", "n/a", "na", "none", "null"}
    protected_values = {"actual", "forecast", "previous", "revised_previous"}
    for event in events:
        key = summary_calendar_event_id(event)
        index = indices.get(key)
        incoming = dict(event)
        incoming["summary_refreshed_at"] = refreshed_at
        if index is None:
            indices[key] = len(merged)
            merged.append(incoming)
            continue
        target = merged[index]
        for name, value in incoming.items():
            if value is None:
                continue
            if name in protected_values and str(value).strip().casefold() in placeholders:
                continue
            target[name] = value
    return merged


def _is_due_for_refresh(value: Any, now: datetime, interval: timedelta) -> bool:
    if not value:
        return True
    try:
        updated = datetime.fromisoformat(str(value))
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=BR_TZ)
        return now - updated.astimezone(BR_TZ) >= interval
    except (TypeError, ValueError):
        return True


def build_calendar_update(
    cached_events: Any,
    history: Any,
    previous_status: Any,
    *,
    now: datetime | None = None,
    biquote_fetch: Callable[..., list[dict[str, Any]]] | None = None,
    fallback_fetch: Callable[[], list[dict[str, Any]]] | None = None,
    ibge_fetch: Callable[..., list[dict[str, Any]]] | None = None,
    official_us_events: Any = None,
    us_official_fetch: Callable[..., Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], bool, list[dict[str, Any]]]:
    """Return current rows, Brazil history, health metadata, and refresh success."""
    now = now or datetime.now(BR_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=BR_TZ)
    now = now.astimezone(BR_TZ)
    today = now.date()
    previous_status = previous_status if isinstance(previous_status, dict) else {}
    history = history if isinstance(history, dict) else {}
    cached = _calendar_rows(cached_events)
    start_date = (today - timedelta(days=7)).isoformat()
    end_date = (today + timedelta(days=90)).isoformat()
    errors: list[str] = []
    incoming: list[dict[str, Any]] = []
    primary_ok = False
    source = ""

    if biquote_fetch:
        try:
            incoming = _calendar_rows(biquote_fetch(start_date, end_date))
            if not incoming:
                raise ValueError("biquote retornou uma janela sem eventos.")
            primary_ok = True
            source = "biquote · calendário econômico US/BR"
        except Exception as exc:
            errors.append(f"biquote: {type(exc).__name__}")

    if not primary_ok and fallback_fetch:
        try:
            incoming = _calendar_rows(fallback_fetch())
            if not incoming:
                raise ValueError("fallback retornou calendário vazio.")
            source = "ForexFactory/Faireconomy · fallback"
        except Exception as exc:
            errors.append(f"fallback: {type(exc).__name__}")

    history_events = _calendar_rows(history.get("events"))
    ibge_updated_at = history.get("ibge_calendar_updated_at")
    ibge_status = history.get("ibge_calendar_status", "not_attempted")
    ibge_refreshed = False
    if ibge_fetch and _is_due_for_refresh(ibge_updated_at, now, timedelta(hours=24)):
        try:
            releases = _calendar_rows(ibge_fetch(today=today))
            history_events.extend(releases)
            ibge_status = f"ok:{len(releases)}"
            ibge_updated_at = now.isoformat(timespec="seconds")
            ibge_refreshed = True
        except Exception as exc:
            ibge_status = f"unavailable:{type(exc).__name__}"
            errors.append(f"IBGE: {type(exc).__name__}")

    official_us = _calendar_rows(official_us_events)
    us_official_updated_at = previous_status.get("us_official_updated_at")
    us_official_status = str(previous_status.get("us_official_status") or "not_attempted")
    us_official_refreshed = False
    if us_official_fetch and _is_due_for_refresh(us_official_updated_at, now, timedelta(hours=24)):
        try:
            result = us_official_fetch(today=today)
            if isinstance(result, dict):
                new_official = _calendar_rows(result.get("events"))
                source_errors = [str(item) for item in result.get("errors", [])]
            else:
                new_official = _calendar_rows(result)
                source_errors = []
            if not new_official:
                raise ValueError("agendas oficiais dos EUA retornaram vazias.")
            official_us = new_official
            us_official_status = "partial" if source_errors else "ok"
            if source_errors:
                errors.extend(f"agenda EUA: {item}" for item in source_errors)
            us_official_updated_at = now.isoformat(timespec="seconds")
            us_official_refreshed = True
        except Exception as exc:
            us_official_status = f"unavailable:{type(exc).__name__}"
            errors.append(f"agenda EUA: {type(exc).__name__}")
    official_us = [
        event for event in official_us
        if _event_currency(event) == "USD"
        and (event_day := _as_date(event.get("date"))) is not None
        and today - timedelta(days=7) <= event_day <= today + timedelta(days=365)
    ]

    official_brazil = [
        event for event in history_events
        if event.get("official_release") and _event_currency(event) == "BRL"
    ]
    candidates = [
        event for event in [*cached, *incoming, *official_brazil, *official_us]
        if _event_currency(event) in SUPPORTED_CURRENCIES
        and (event_day := _as_date(event.get("date"))) is not None
        and today - timedelta(days=7) <= event_day <= today + timedelta(days=365)
    ]
    success = bool(incoming) or ibge_refreshed or us_official_refreshed
    if success:
        merged = merge_calendar_snapshot_events(candidates, now.isoformat(timespec="seconds"))
    else:
        merged = [
            event for event in cached
            if _event_currency(event) in SUPPORTED_CURRENCIES
            and (event_day := _as_date(event.get("date"))) is not None
            and today - timedelta(days=7) <= event_day <= today + timedelta(days=365)
        ]
    merged.sort(key=_sort_key)

    history_payload = merge_calendar_history(
        history,
        [incoming, official_brazil],
        now=now,
    )
    history_payload["ibge_calendar_status"] = ibge_status
    if ibge_updated_at:
        history_payload["ibge_calendar_updated_at"] = ibge_updated_at

    last_success_at = now.isoformat(timespec="seconds") if success else previous_status.get("last_success_at")
    if primary_ok:
        state = "ok"
    elif incoming:
        state = "degraded"
    elif success:
        state = "degraded"
    else:
        state = "stale" if cached else "offline"
    if not source and us_official_refreshed:
        source = "BEA/Federal Reserve · agendas oficiais"
    elif not source and ibge_refreshed:
        source = "IBGE · calendário oficial"
    source_labels = [source] if source else []
    if official_us and us_official_status in {"ok", "partial"} and not any("BEA/Federal Reserve" in item for item in source_labels):
        source_labels.append("BEA/Federal Reserve")
    if official_brazil and str(ibge_status).startswith("ok:") and "IBGE" not in " ".join(source_labels):
        source_labels.append("IBGE")
    status = {
        "state": state,
        "source": " + ".join(source_labels) or str(previous_status.get("source") or ""),
        "updated_at": now.isoformat(timespec="seconds"),
        "last_success_at": last_success_at,
        "event_count": len(merged),
        "currencies": sorted({_event_currency(event) for event in merged}),
        "ibge_status": ibge_status,
        "us_official_status": us_official_status,
        "us_official_updated_at": us_official_updated_at,
        "errors": errors,
    }
    return merged if success or cached else [], history_payload, status, success, official_us
