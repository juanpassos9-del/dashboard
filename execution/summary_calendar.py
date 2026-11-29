"""Date and relevance helpers for the summary-page economic calendar."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any


def _event_date(event: dict[str, Any]) -> date | None:
    raw = str(event.get("date") or event.get("Date") or event.get("datetime") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _is_relevant(event: dict[str, Any]) -> bool:
    impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
    return impact in {"high", "medium", "alto", "médio", "medio"}


def _sort_key(event: dict[str, Any]) -> tuple[str, str, int]:
    event_day = _event_date(event)
    impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").casefold()
    return (
        event_day.isoformat() if event_day else "9999-12-31",
        str(event.get("time") or event.get("Hora") or "99:99"),
        0 if impact in {"high", "alto"} else 1,
    )


def split_summary_calendar_events(
    events: list[dict[str, Any]] | None,
    today: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], date, date]:
    """Return today's events and future high/medium events through the week end.

    On Sunday the upcoming window advances to the next Monday-Sunday week.
    """
    week_end = today + timedelta(days=(6 - today.weekday()))
    if today.weekday() == 6:
        week_end = today + timedelta(days=7)
    week_start = today + timedelta(days=1)
    valid = [
        event for event in (events or [])
        if isinstance(event, dict) and _is_relevant(event) and _event_date(event) is not None
    ]
    today_events = [event for event in valid if _event_date(event) == today]
    week_events = [
        event for event in valid
        if week_start <= _event_date(event) <= week_end
    ]
    return sorted(today_events, key=_sort_key), sorted(week_events, key=_sort_key), week_start, week_end
