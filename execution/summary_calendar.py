"""Date and relevance helpers for the summary-page economic calendar."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
import unicodedata


_COUNTRY_ALIASES = {
    "USD": ("USD", "Estados Unidos · USD"),
    "US": ("USD", "Estados Unidos · USD"),
    "USA": ("USD", "Estados Unidos · USD"),
    "U S": ("USD", "Estados Unidos · USD"),
    "UNITED STATES": ("USD", "Estados Unidos · USD"),
    "UNITED STATES DOLLAR": ("USD", "Estados Unidos · USD"),
    "ESTADOS UNIDOS": ("USD", "Estados Unidos · USD"),
    "BRL": ("BRL", "Brasil · BRL"),
    "BRAZIL": ("BRL", "Brasil · BRL"),
    "BRASIL": ("BRL", "Brasil · BRL"),
    "EUR": ("EUR", "Zona do Euro · EUR"),
    "EUROZONE": ("EUR", "Zona do Euro · EUR"),
    "GBP": ("GBP", "Reino Unido · GBP"),
    "UK": ("GBP", "Reino Unido · GBP"),
    "UNITED KINGDOM": ("GBP", "Reino Unido · GBP"),
    "JPY": ("JPY", "Japão · JPY"),
    "CAD": ("CAD", "Canadá · CAD"),
    "AUD": ("AUD", "Austrália · AUD"),
    "NZD": ("NZD", "Nova Zelândia · NZD"),
    "CHF": ("CHF", "Suíça · CHF"),
    "CNY": ("CNY", "China · CNY"),
}


def summary_calendar_country(event: dict[str, Any]) -> tuple[str, str]:
    """Return a stable country/currency key and a readable label for a calendar row."""
    raw = str(
        event.get("currency") or event.get("País") or event.get("Pais")
        or event.get("country") or event.get("Country") or "N/D"
    ).strip()
    normalized = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode().upper()
    normalized = " ".join(normalized.split())
    if normalized in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[normalized]
    code = normalized if normalized else "N/D"
    return code, raw or "N/D"


def summary_calendar_impact(event: dict[str, Any]) -> str:
    impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
    if impact in {"high", "alto"}:
        return "HIGH"
    if impact in {"medium", "médio", "medio"}:
        return "MEDIUM"
    if impact in {"low", "baixo"}:
        return "LOW"
    if impact in {"holiday", "feriado"}:
        return "HOLIDAY"
    return "UNKNOWN"


def filter_summary_calendar_events(
    events: list[dict[str, Any]] | None,
    countries: set[str] | None = None,
    impacts: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter calendar rows for display without mutating the source records."""
    country_filter = set(countries or ())
    impact_filter = set(impacts or ())
    return [
        event for event in (events or [])
        if isinstance(event, dict)
        and (not country_filter or summary_calendar_country(event)[0] in country_filter)
        and (not impact_filter or summary_calendar_impact(event) in impact_filter)
    ]


def next_important_summary_calendar_events(
    events: list[dict[str, Any]] | None,
    today: date,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return the next high/medium events chronologically after today."""
    upcoming = [
        event for event in (events or [])
        if isinstance(event, dict)
        and (_event_date(event) is not None)
        and _event_date(event) > today
        and _is_relevant(event)
    ]
    upcoming.sort(key=lambda event: (
        _event_date(event),
        str(event.get("time") or event.get("Hora") or "99:99"),
        _impact_tier(event),
    ))
    return upcoming[:max(0, int(limit))]


def _event_date(event: dict[str, Any]) -> date | None:
    raw = str(event.get("date") or event.get("Date") or event.get("datetime") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _is_relevant(event: dict[str, Any]) -> bool:
    impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
    return impact in {"high", "medium", "alto", "médio", "medio"}


def _impact_tier(event: dict[str, Any]) -> int:
    impact = str(event.get("impact") or event.get("importance") or event.get("Impact") or "").strip().casefold()
    if impact in {"high", "alto"}:
        return 0
    if impact in {"medium", "médio", "medio"}:
        return 1
    if impact in {"low", "baixo"}:
        return 2
    if impact in {"holiday", "feriado"}:
        return 3
    return 4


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


def split_all_summary_calendar_events(
    events: list[dict[str, Any]] | None,
    today: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], date, date]:
    """Return all dated events for today and the remaining local calendar week."""
    week_end = today + timedelta(days=(6 - today.weekday()))
    if today.weekday() == 6:
        week_end = today + timedelta(days=7)
    week_start = today + timedelta(days=1)
    valid = [
        event for event in (events or [])
        if isinstance(event, dict) and _event_date(event) is not None
    ]

    def sort_key(event: dict[str, Any]) -> tuple[str, int, str]:
        event_day = _event_date(event)
        return (
            event_day.isoformat() if event_day else "9999-12-31",
            _impact_tier(event),
            str(event.get("time") or event.get("Hora") or "99:99"),
        )

    today_events = [event for event in valid if _event_date(event) == today]
    week_events = [event for event in valid if week_start <= _event_date(event) <= week_end]
    return sorted(today_events, key=sort_key), sorted(week_events, key=sort_key), week_start, week_end


def find_next_summary_event(
    events: list[dict[str, Any]] | None,
    now: datetime,
) -> tuple[dict[str, Any] | None, datetime | None]:
    """Find the next high/medium event using the dashboard's local timezone."""
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for event in events or []:
        if not isinstance(event, dict) or not _is_relevant(event):
            continue
        event_day = _event_date(event)
        if event_day is None or event_day < now.date():
            continue
        raw_time = str(event.get("time") or event.get("Hora") or "")[:5]
        try:
            parsed_time = time.fromisoformat(raw_time)
        except ValueError:
            parsed_time = now.timetz().replace(tzinfo=None) if event_day == now.date() else time.min
        event_at = datetime.combine(event_day, parsed_time, tzinfo=now.tzinfo)
        if event_at >= now:
            candidates.append((event_at, event))
    if not candidates:
        return None, None
    event_at, event = min(candidates, key=lambda row: row[0])
    return event, event_at
