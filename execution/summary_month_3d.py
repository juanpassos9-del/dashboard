"""Prepare sourced economic-calendar events for the Summary 3D views."""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, timedelta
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


def filter_public_calendar_events(events: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Exclude rows explicitly attributed to Forex Factory/Faireconomy."""
    allowed = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        source_text = " ".join(
            str(event.get(field) or "")
            for field in ("source", "provider", "source_name", "source_url", "url", "fonte")
        ).casefold()
        normalized_source = "".join(char for char in source_text if char.isalnum())
        if "forexfactory" not in normalized_source and "faireconomy" not in normalized_source:
            allowed.append(event)
    return allowed


def build_month_calendar_view(
    events: list[dict[str, Any]] | None,
    year: int,
    month: int,
    *,
    countries: set[str] | None = None,
    impacts: set[str] | None = None,
    selected_date: date | None = None,
) -> dict[str, Any]:
    """Return month tiles and filtered, positioned event markers."""
    weeks = calendar.Calendar(firstweekday=calendar.MONDAY).monthdayscalendar(year, month)
    weeks = (weeks + [[0] * 7] * 6)[:6]
    day_positions: dict[int, tuple[int, float]] = {}
    tiles = []
    for week_index, week in enumerate(weeks):
        y = 5 - week_index + 0.5
        for weekday, day in enumerate(week):
            if not day:
                continue
            day_positions[day] = (weekday, y)
            tiles.append({
                "day": day,
                "date": date(year, month, day).isoformat(),
                "x": weekday + 0.5,
                "y": y,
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
    for event_day, day_events in grouped.items():
        day_events.sort(key=lambda event: (
            {"HIGH": 0, "MEDIUM": 1, "LOW": 2}.get(summary_calendar_impact(event), 3),
            str(event.get("time") or event.get("Hora") or "99:99"),
            str(event.get("event") or event.get("Evento") or event.get("name") or ""),
        ))
        weekday, y = day_positions[event_day.day]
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
        "selected_date": selected_date.isoformat() if selected_date else None,
        "event_count": len(points),
        "event_days": len(grouped),
        "impact_counts": dict(impact_counts),
    }


def build_glass_grid_geometry(tiles: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """Return translucent cell meshes and edge paths for the 3D calendar grid."""
    geometry: dict[str, list[Any]] = {
        "x": [], "y": [], "z": [], "i": [], "j": [], "k": [], "facecolor": [],
        "edge_x": [], "edge_y": [], "edge_z": [],
        "selected_x": [], "selected_y": [], "selected_z": [],
    }
    for tile in tiles:
        left, right = tile["x"] - 0.44, tile["x"] + 0.44
        bottom, top = tile["y"] - 0.44, tile["y"] + 0.44
        start = len(geometry["x"])
        geometry["x"].extend([left, right, right, left])
        geometry["y"].extend([bottom, bottom, top, top])
        geometry["z"].extend([0.065] * 4)
        geometry["i"].extend([start, start])
        geometry["j"].extend([start + 1, start + 2])
        geometry["k"].extend([start + 2, start + 3])
        selected = tile.get("selected", False)
        geometry["facecolor"].extend(
            ["rgba(66, 232, 213, 0.24)" if selected else "rgba(95, 153, 181, 0.13)"] * 2
        )

        edge_x = geometry["selected_x"] if selected else geometry["edge_x"]
        edge_y = geometry["selected_y"] if selected else geometry["edge_y"]
        edge_z = geometry["selected_z"] if selected else geometry["edge_z"]
        edge_x.extend([left, right, right, left, left, None])
        edge_y.extend([bottom, bottom, top, top, bottom, None])
        edge_z.extend([0.075] * 5 + [None])
    return geometry


def build_week_calendar_view(
    events: list[dict[str, Any]] | None,
    week_start: date,
    *,
    countries: set[str] | None = None,
    impacts: set[str] | None = None,
    selected_date: date | None = None,
) -> dict[str, Any]:
    """Return seven Monday-to-Sunday tiles and their filtered event markers."""
    week_start = week_start - timedelta(days=week_start.weekday())
    week_days = [week_start + timedelta(days=offset) for offset in range(7)]
    day_positions = {day: (index, 0.5) for index, day in enumerate(week_days)}
    tiles = [
        {
            "day": day.day,
            "date": day.isoformat(),
            "x": index + 0.5,
            "y": 0.5,
            "selected": day == selected_date,
        }
        for index, day in enumerate(week_days)
    ]

    filtered = filter_summary_calendar_events(events, countries, impacts)
    grouped: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for event in filtered:
        if not isinstance(event, dict):
            continue
        event_day = _event_day(event)
        if event_day in day_positions:
            grouped[event_day].append(event)

    points = []
    impact_counts: dict[str, int] = defaultdict(int)
    for event_day, day_events in grouped.items():
        day_events.sort(key=lambda event: (
            {"HIGH": 0, "MEDIUM": 1, "LOW": 2}.get(summary_calendar_impact(event), 3),
            str(event.get("time") or event.get("Hora") or "99:99"),
            str(event.get("event") or event.get("Evento") or event.get("name") or ""),
        ))
        weekday, y = day_positions[event_day]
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
                "forecast": str(event.get("forecast") or event.get("consensus") or event.get("consenso") or event.get("Projeção") or "—"),
                "previous": str(event.get("previous") or event.get("Anterior") or "—"),
                "source": str(event.get("source") or event.get("fonte") or "Fonte não informada"),
            })
            impact_counts[impact] += 1

    return {
        "week_start": week_start.isoformat(),
        "week_end": week_days[-1].isoformat(),
        "tiles": tiles,
        "points": points,
        "selected_date": selected_date.isoformat() if selected_date else None,
        "event_count": len(points),
        "event_days": len(grouped),
        "impact_counts": dict(impact_counts),
    }
