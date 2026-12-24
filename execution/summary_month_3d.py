"""Prepare sourced economic-calendar events for the Summary 3D month view."""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date
from typing import Any

from execution.summary_calendar import (
    filter_summary_calendar_events,
    summary_calendar_country,
    summary_calendar_impact,
)


IMPACT_HEIGHTS = {
    "HIGH": 2.55,
    "MEDIUM": 1.8,
    "LOW": 1.05,
    "HOLIDAY": 0.55,
    "UNKNOWN": 0.45,
}


def _event_day(event: dict[str, Any]) -> date | None:
    raw = str(event.get("date") or event.get("Date") or event.get("datetime") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def build_month_calendar_view(
    events: list[dict[str, Any]] | None,
    year: int,
    month: int,
    *,
    countries: set[str] | None = None,
    impacts: set[str] | None = None,
    selected_date: date | None = None,
) -> dict[str, Any]:
    """Return month tiles, impact terrain, and filtered event markers."""
    weeks = calendar.Calendar(firstweekday=calendar.MONDAY).monthdayscalendar(year, month)
    weeks = (weeks + [[0] * 7] * 6)[:6]
    day_positions: dict[int, tuple[int, float]] = {}
    tiles = []
    surface_z = [[0.08 for _ in range(7)] for _ in range(6)]
    surface_intensity = [[0.0 for _ in range(7)] for _ in range(6)]
    surface_dates = [["" for _ in range(7)] for _ in range(6)]
    surface_event_counts = [[0 for _ in range(7)] for _ in range(6)]
    for week_index, week in enumerate(weeks):
        y = 5 - week_index + 0.5
        for weekday, day in enumerate(week):
            if not day:
                continue
            day_positions[day] = (weekday, y)
            surface_dates[week_index][weekday] = date(year, month, day).isoformat()
            tiles.append({
                "day": day,
                "date": date(year, month, day).isoformat(),
                "x": weekday + 0.5,
                "y": y,
                "height": 0.08,
                "intensity": 0.0,
                "event_count": 0,
                "selected": selected_date == date(year, month, day),
            })

    filtered = filter_summary_calendar_events(events, countries, impacts)
    grouped: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for event in filtered:
        if not isinstance(event, dict):
            continue
        event_day = _event_day(event)
        if event_day and event_day.year == year and event_day.month == month:
            grouped[event_day].append(event)

    points = []
    impact_counts: dict[str, int] = defaultdict(int)
    tile_by_day = {tile["day"]: tile for tile in tiles}
    intensity_weights = {"HIGH": 1.0, "MEDIUM": 0.65, "LOW": 0.3, "HOLIDAY": 0.15, "UNKNOWN": 0.2}
    for event_day, day_events in grouped.items():
        day_events.sort(key=lambda event: (
            {"HIGH": 0, "MEDIUM": 1, "LOW": 2}.get(summary_calendar_impact(event), 3),
            str(event.get("time") or event.get("Hora") or "99:99"),
            str(event.get("event") or event.get("Evento") or event.get("name") or ""),
        ))
        weekday, y = day_positions[event_day.day]
        intensity = min(3.0, sum(intensity_weights[summary_calendar_impact(event)] for event in day_events))
        height = 0.08 + intensity * 0.55
        tile = tile_by_day[event_day.day]
        tile.update({"height": height, "intensity": intensity, "event_count": len(day_events)})
        week_index = 5 - int(y - 0.5)
        surface_z[week_index][weekday] = height
        surface_intensity[week_index][weekday] = intensity
        surface_event_counts[week_index][weekday] = len(day_events)
        offset_step = min(0.11, 0.48 / max(1, len(day_events) - 1))
        for index, event in enumerate(day_events):
            impact = summary_calendar_impact(event)
            currency, country_label = summary_calendar_country(event)
            offset = (index - (len(day_events) - 1) / 2) * offset_step
            points.append({
                "day": event_day.day,
                "date": event_day.isoformat(),
                "x": weekday + 0.5 + offset,
                "y": y,
                "z": IMPACT_HEIGHTS[impact],
                "impact": impact,
                "currency": currency,
                "country_label": country_label,
                "time": str(event.get("time") or event.get("Hora") or "Horário n/d"),
                "label": str(event.get("event") or event.get("Evento") or event.get("name") or "Evento macro"),
                "actual": str(event.get("actual") or event.get("Atual") or event.get("realizado") or "—"),
                "forecast": str(event.get("forecast") or event.get("projection") or event.get("Projeção") or "—"),
                "previous": str(event.get("previous") or event.get("Anterior") or "—"),
                "source": str(event.get("source") or event.get("fonte") or "Fonte não informada"),
            })
            impact_counts[impact] += 1

    return {
        "year": year,
        "month": month,
        "tiles": tiles,
        "points": points,
        "surface_z": surface_z,
        "surface_intensity": surface_intensity,
        "surface_dates": surface_dates,
        "surface_event_counts": surface_event_counts,
        "selected_date": selected_date.isoformat() if selected_date else None,
        "event_count": len(points),
        "event_days": len(grouped),
        "impact_counts": dict(impact_counts),
    }
