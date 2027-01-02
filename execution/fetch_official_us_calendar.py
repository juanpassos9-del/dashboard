"""Public US release dates from the BEA calendar and Federal Reserve FOMC page."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup


BR_TZ = ZoneInfo("America/Sao_Paulo")
NY_TZ = ZoneInfo("America/New_York")
BEA_ICS_URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
FED_CALENDAR_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
MONTHS = {
    name: index for index, name in enumerate(
        ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"),
        start=1,
    )
}


def _unfold_ical(text: str) -> list[str]:
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    return [line.strip() for line in unfolded.splitlines() if line.strip()]


def _ical_value(line: str) -> tuple[str, dict[str, str], str] | None:
    if ":" not in line:
        return None
    head, value = line.split(":", 1)
    parts = head.split(";")
    params = {}
    for item in parts[1:]:
        if "=" in item:
            key, param_value = item.split("=", 1)
            params[key.upper()] = param_value.strip('"')
    return parts[0].upper(), params, value


def parse_bea_ics(text: str, today: date | None = None) -> list[dict[str, Any]]:
    today = today or datetime.now(BR_TZ).date()
    start, end = today - timedelta(days=7), today + timedelta(days=365)
    events: list[dict[str, Any]] = []
    current: dict[str, tuple[dict[str, str], str]] | None = None
    for line in _unfold_ical(text):
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current:
                raw_start = current.get("DTSTART", ({}, ""))[1]
                params = current.get("DTSTART", ({}, ""))[0]
                try:
                    if raw_start.endswith("Z"):
                        release_dt = datetime.strptime(raw_start, "%Y%m%dT%H%M%SZ").replace(tzinfo=ZoneInfo("UTC"))
                    else:
                        fmt = "%Y%m%dT%H%M%S" if len(raw_start) > 13 else "%Y%m%dT%H%M"
                        release_dt = datetime.strptime(raw_start, fmt).replace(
                            tzinfo=ZoneInfo(params.get("TZID", "America/New_York"))
                        )
                    local_dt = release_dt.astimezone(BR_TZ)
                except (ValueError, KeyError):
                    current = None
                    continue
                if start <= local_dt.date() <= end:
                    summary = current.get("SUMMARY", ({}, ""))[1].replace("\\,", ",").replace("\\;", ";")
                    uid = current.get("UID", ({}, ""))[1]
                    events.append({
                        "date": local_dt.strftime("%Y-%m-%d"),
                        "time": local_dt.strftime("%H:%M"),
                        "currency": "USD",
                        "country": "US",
                        "event": summary or "BEA economic release",
                        "impact": "HIGH" if any(token in summary.casefold() for token in ("gdp", "personal income and outlays")) else "MEDIUM",
                        "actual": "---",
                        "forecast": "---",
                        "previous": "---",
                        "official_release": True,
                        "source": "BEA · agenda oficial",
                        "source_url": BEA_ICS_URL,
                        "release_id": uid,
                        "event_type": "official_release_schedule",
                    })
            current = None
            continue
        if current is None:
            continue
        parsed = _ical_value(line)
        if parsed:
            name, params, value = parsed
            current[name] = (params, value)
    return sorted(events, key=lambda item: (item["date"], item["time"], item["event"]))


def parse_fed_calendar(html: str, today: date | None = None) -> list[dict[str, Any]]:
    today = today or datetime.now(BR_TZ).date()
    soup = BeautifulSoup(html, "html.parser")
    events = []
    for row in soup.select("div.fomc-meeting"):
        heading = row.find_previous("h4")
        heading_text = heading.get_text(" ", strip=True) if heading else ""
        match_year = re.search(r"(20\d{2})\s+FOMC Meetings", heading_text)
        month_node = row.select_one(".fomc-meeting__month")
        date_node = row.select_one(".fomc-meeting__date")
        if not match_year or not month_node or not date_node:
            continue
        year = int(match_year.group(1))
        month = MONTHS.get(month_node.get_text(" ", strip=True))
        match_day = re.search(r"(\d{1,2})(?:\s*-\s*(\d{1,2}))?", date_node.get_text(" ", strip=True))
        if not month or not match_day:
            continue
        first_day = int(match_day.group(1))
        try:
            meeting_date = date(year, month, first_day)
        except ValueError:
            continue
        if not today - timedelta(days=7) <= meeting_date <= today + timedelta(days=365):
            continue
        row_text = row.get_text(" ", strip=True)
        strategy_meeting = "strategy meeting" in row_text.casefold()
        title = "FOMC · reunião de estratégia" if strategy_meeting else "FOMC · reunião de política monetária"
        events.append({
            "date": meeting_date.isoformat(),
            "time": "",
            "currency": "USD",
            "country": "US",
            "event": title,
            "impact": "HIGH",
            "actual": "---",
            "forecast": "---",
            "previous": "---",
            "official_release": True,
            "source": "Federal Reserve · calendário FOMC",
            "source_url": FED_CALENDAR_URL,
            "release_id": f"FOMC-{year}-{month:02d}-{first_day:02d}",
            "event_type": "central_bank_meeting",
        })
    return sorted(events, key=lambda item: (item["date"], item["event"]))


def fetch_official_us_calendar(today: date | None = None, timeout: int = 20) -> dict[str, Any]:
    today = today or datetime.now(BR_TZ).date()
    headers = {"User-Agent": "TradingStrategyDashboard/1.0 (public calendar collector)"}
    events: list[dict[str, Any]] = []
    sources: list[str] = []
    errors: list[str] = []
    try:
        response = requests.get(BEA_ICS_URL, timeout=timeout, headers=headers)
        response.raise_for_status()
        rows = parse_bea_ics(response.text, today=today)
        if rows:
            events.extend(rows)
            sources.append("BEA")
    except Exception as exc:
        errors.append(f"BEA: {type(exc).__name__}")
    try:
        response = requests.get(FED_CALENDAR_URL, timeout=timeout, headers=headers)
        response.raise_for_status()
        rows = parse_fed_calendar(response.text, today=today)
        if rows:
            events.extend(rows)
            sources.append("Federal Reserve")
    except Exception as exc:
        errors.append(f"Federal Reserve: {type(exc).__name__}")
    if not events:
        raise RuntimeError("Nenhuma agenda oficial dos EUA foi carregada: " + "; ".join(errors))
    return {"events": events, "sources": sources, "errors": errors}
