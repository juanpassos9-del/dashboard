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


def summary_calendar_has_actual(event: dict[str, Any]) -> bool:
    """Whether the feed contains a released value rather than a placeholder."""
    value = next((
        event[key] for key in ("actual", "Atual", "realizado")
        if key in event and event[key] is not None and str(event[key]).strip() != ""
    ), "")
    return str(value if value is not None else "").strip().casefold() not in {
        "", "---", "--", "—", "-", "n/a", "na", "none", "null",
    }


def _calendar_identity_parts(event: dict[str, Any]) -> tuple[str, str, str, str]:
    raw_date = str(event.get("date") or event.get("Date") or event.get("data") or event.get("datetime") or "")
    date_value = raw_date[:10]
    raw_time = str(event.get("time") or event.get("Hora") or "")[:5]
    if not raw_time and len(raw_date) >= 16:
        raw_time = raw_date[11:16]
    currency = summary_calendar_country(event)[0]
    raw_name = str(event.get("event") or event.get("Evento") or event.get("name") or event.get("title") or "")
    name = unicodedata.normalize("NFKD", raw_name).encode("ascii", "ignore").decode().casefold()
    name = " ".join("".join(char if char.isalnum() else " " for char in name).split())
    return date_value, raw_time, currency, name


def summary_calendar_event_id(event: dict[str, Any]) -> str:
    """Stable identity shared by cached and live versions of one event."""
    return "|".join(_calendar_identity_parts(event))


def _calendar_value(event: dict[str, Any], *keys: str, default: str = "—") -> str:
    for key in keys:
        value = event.get(key)
        if value is not None and str(value).strip().casefold() not in {"", "---", "--", "—", "-", "n/a", "na", "none", "null"}:
            return str(value).strip()
    return default


def merge_summary_calendar_updates(
    cached_events: list[dict[str, Any]] | None,
    live_events: list[dict[str, Any]] | None,
    *,
    refreshed_at: str,
) -> list[dict[str, Any]]:
    """Overlay fresh Investing values without erasing known results with placeholders."""
    merged = [dict(event) for event in cached_events or [] if isinstance(event, dict)]
    exact_index = {summary_calendar_event_id(event): index for index, event in enumerate(merged)}
    core_indices: dict[tuple[str, str, str], list[int]] = {}
    named_indices: dict[tuple[str, str, str], list[int]] = {}
    for index, event in enumerate(merged):
        date_value, time_value, currency, name = _calendar_identity_parts(event)
        core_indices.setdefault((date_value, time_value, currency), []).append(index)
        if name:
            named_indices.setdefault((date_value, currency, name), []).append(index)

    for live_event in live_events or []:
        if not isinstance(live_event, dict):
            continue
        identity = summary_calendar_event_id(live_event)
        index = exact_index.get(identity)
        date_value, time_value, currency, name = _calendar_identity_parts(live_event)
        if index is None:
            candidates = core_indices.get((date_value, time_value, currency), [])
            if len(candidates) == 1:
                index = candidates[0]
        if index is None and name:
            candidates = named_indices.get((date_value, currency, name), [])
            if len(candidates) == 1:
                index = candidates[0]

        incoming = dict(live_event)
        incoming["summary_refreshed_at"] = refreshed_at
        if index is None:
            exact_index[identity] = len(merged)
            core_indices.setdefault((date_value, time_value, currency), []).append(len(merged))
            if name:
                named_indices.setdefault((date_value, currency, name), []).append(len(merged))
            merged.append(incoming)
            continue

        target = dict(merged[index])
        for key, value in incoming.items():
            if value is None:
                continue
            if key == "forecast_source" and incoming.get("source") == "biquote" and target.get("forecast_source"):
                continue
            if key in {"actual", "Atual", "realizado"} and not summary_calendar_has_actual({"actual": value}):
                continue
            if key in {"forecast", "consensus", "consenso", "previous", "Anterior"}:
                if str(value).strip().casefold() in {"", "---", "--", "—", "-", "n/a", "na", "none", "null"}:
                    continue
                existing = target.get(key)
                if incoming.get("source") == "biquote" and existing is not None and str(existing).strip().casefold() not in {"", "---", "--", "—", "-", "n/a", "na", "none", "null"}:
                    target.setdefault("forecast_source", target.get("source") or "agenda em cache")
                    continue
            target[key] = value
        if incoming.get("source") == "biquote" and summary_calendar_has_actual(incoming):
            target["actual_source"] = "biquote"
        merged[index] = target
        exact_index[summary_calendar_event_id(target)] = index
        target_date, _, target_currency, target_name = _calendar_identity_parts(target)
        if target_name:
            named = named_indices.setdefault((target_date, target_currency, target_name), [])
            if index not in named:
                named.append(index)
    return merged


def update_summary_calendar_scenario_history(
    history: list[dict[str, Any]] | None,
    event: dict[str, Any],
    reading: dict[str, Any],
    *,
    stage: str,
    captured_at: str,
    limit: int = 500,
) -> tuple[list[dict[str, Any]], bool]:
    """Keep the first stable pre-release view and the first realized-data view."""
    if stage not in {"pre", "post"}:
        raise ValueError("stage must be 'pre' or 'post'")
    rows = [dict(item) for item in history or [] if isinstance(item, dict)]
    event_id = summary_calendar_event_id(event)
    index = next((i for i, item in enumerate(rows) if item.get("event_id") == event_id), None)
    if index is None:
        date_value, time_value, currency, _ = _calendar_identity_parts(event)
        core_matches = [
            i for i, item in enumerate(rows)
            if (str(item.get("date") or ""), str(item.get("time") or ""), str(item.get("currency") or ""))
            == (date_value, time_value, currency)
        ]
        if len(core_matches) == 1:
            index = core_matches[0]
    row = rows[index] if index is not None else {
        "event_id": event_id,
        "date": _calendar_identity_parts(event)[0],
        "time": _calendar_identity_parts(event)[1],
        "currency": _calendar_identity_parts(event)[2],
        "event": _calendar_value(event, "event", "Evento", "name", default="Evento"),
    }
    identity_changed = row.get("event_id") != event_id
    row["event_id"] = event_id
    row["event"] = _calendar_value(event, "event", "Evento", "name", default=row.get("event", "Evento"))
    existing = row.get(stage)
    candidate = {
        "captured_at": captured_at,
        "forecast": _calendar_value(event, "forecast", "consensus", "consenso", "Previsão", "Projeção"),
        "previous": _calendar_value(event, "previous", "Anterior"),
        "surprise_label": str(reading.get("surprise_label") or "—"),
        "macro_shock": str(reading.get("macro_shock") or "Neutro"),
        "risk_classification": str(reading.get("risk_classification") or "Neutro"),
        "asset_impacts": dict(reading.get("asset_impacts") or {}),
        "operational_summary": str(reading.get("operational_summary") or ""),
    }
    if stage == "post":
        candidate["actual"] = _calendar_value(event, "actual", "Atual", "realizado")
        candidate["source"] = _calendar_value(event, "source", "fonte", default="")
        candidate["data_refreshed_at"] = _calendar_value(
            event,
            "summary_refreshed_at",
            default=(existing.get("data_refreshed_at") or existing.get("captured_at") or captured_at)
            if isinstance(existing, dict) else captured_at,
        )

    if stage == "pre" and isinstance(existing, dict):
        if identity_changed:
            rows[index] = row
            return rows, True
        return rows, False
    comparable = {key: value for key, value in candidate.items() if key != "captured_at"}
    if isinstance(existing, dict) and {key: value for key, value in existing.items() if key != "captured_at"} == comparable:
        if identity_changed:
            rows[index] = row
            return rows, True
        return rows, False
    row[stage] = candidate
    if index is None:
        rows.append(row)
    else:
        rows[index] = row
    max_rows = max(1, int(limit))
    return rows[-max_rows:], True


def apply_summary_calendar_scenario_history(
    events: list[dict[str, Any]] | None,
    history: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Restore a previously observed actual value when the current feed is stale."""
    merged = [dict(event) for event in events or [] if isinstance(event, dict)]
    valid_history = [item for item in history or [] if isinstance(item, dict)]
    for index, event in enumerate(merged):
        if summary_calendar_has_actual(event):
            continue
        event_id = summary_calendar_event_id(event)
        match = next((item for item in valid_history if item.get("event_id") == event_id), None)
        if match is None:
            date_value, time_value, currency, _ = _calendar_identity_parts(event)
            candidates = [
                item for item in valid_history
                if (str(item.get("date") or ""), str(item.get("time") or ""), str(item.get("currency") or ""))
                == (date_value, time_value, currency)
            ]
            match = candidates[0] if len(candidates) == 1 else None
        post = match.get("post") if isinstance(match, dict) else None
        if not isinstance(post, dict) or not summary_calendar_has_actual({"actual": post.get("actual")}):
            continue
        restored = dict(event)
        restored["actual"] = post["actual"]
        if not summary_calendar_has_actual(restored):
            continue
        if not summary_calendar_has_actual({"actual": restored.get("forecast")}) and post.get("forecast"):
            restored["forecast"] = post["forecast"]
        if not summary_calendar_has_actual({"actual": restored.get("previous")}) and post.get("previous"):
            restored["previous"] = post["previous"]
        restored["summary_refreshed_at"] = post.get("data_refreshed_at") or post.get("captured_at") or ""
        restored["summary_actual_from_history"] = True
        if post.get("source"):
            restored["source"] = post["source"]
        merged[index] = restored
    return merged


def summary_day_calendar_brief(
    events: list[dict[str, Any]] | None,
    today: date,
    now: datetime,
    *,
    limit_per_phase: int = 3,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Select a compact set of today's high/medium events, past and upcoming."""
    phases: dict[str, list[dict[str, Any]]] = {"past": [], "upcoming": [], "unknown": []}
    for event in events or []:
        if not isinstance(event, dict) or _event_date(event) != today:
            continue
        if summary_calendar_impact(event) not in {"HIGH", "MEDIUM"}:
            continue
        raw_time = str(event.get("time") or event.get("Hora") or "")[:5]
        try:
            parsed_time = time.fromisoformat(raw_time)
            event_at = datetime.combine(today, parsed_time, tzinfo=now.tzinfo)
        except ValueError:
            event_at = None

        if summary_calendar_has_actual(event):
            phase, state = "past", "DIVULGADO"
        elif event_at is None:
            phase, state = "unknown", "HORÁRIO N/D"
        elif event_at <= now:
            phase, state = "past", "HORÁRIO PASSOU · RESULTADO PENDENTE"
        else:
            phase, state = "upcoming", "EM BREVE"
        phases[phase].append({"event": event, "phase": phase, "state": state, "event_at": event_at})

    def impact_tier(row: dict[str, Any]) -> int:
        return 0 if summary_calendar_impact(row["event"]) == "HIGH" else 1

    past_ranked = sorted(
        phases["past"],
        key=lambda row: (impact_tier(row), -(row["event_at"].timestamp() if row["event_at"] else 0)),
    )
    upcoming_ranked = sorted(
        phases["upcoming"],
        key=lambda row: (impact_tier(row), row["event_at"]),
    )
    unknown_ranked = sorted(phases["unknown"], key=impact_tier)
    limit = max(0, int(limit_per_phase))
    selected = (
        sorted(past_ranked[:limit], key=lambda row: row["event_at"] or datetime.min.replace(tzinfo=now.tzinfo))
        + sorted(upcoming_ranked[:limit], key=lambda row: row["event_at"])
        + unknown_ranked[:min(1, limit)]
    )
    counts = {
        "past": len(phases["past"]),
        "upcoming": len(phases["upcoming"]),
        "unknown": len(phases["unknown"]),
        "hidden": max(0, len(past_ranked) - limit) + max(0, len(upcoming_ranked) - limit) + max(0, len(unknown_ranked) - min(1, limit)),
    }
    return selected, counts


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
