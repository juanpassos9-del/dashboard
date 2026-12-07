"""Session state and observed cross-asset performance for the summary page."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from execution.market_clock import BR_TZ, MARKET_SESSION_SCHEDULES, active_market_sessions


REGION_ORDER = ("ÁSIA", "EUROPA", "NOVA YORK", "BRASIL")
SESSION_HISTORY_HOURS = 24


def _as_brasilia(now: datetime | None) -> datetime:
    current = now or datetime.now(BR_TZ)
    if current.tzinfo is None:
        return current.replace(tzinfo=BR_TZ)
    return current.astimezone(BR_TZ)


def _schedule_interval(schedule: dict[str, str], local_day: date) -> tuple[datetime, datetime]:
    zone = ZoneInfo(schedule["timezone"])
    start = datetime.combine(local_day, time.fromisoformat(schedule["open"]), tzinfo=zone)
    end = datetime.combine(local_day, time.fromisoformat(schedule["close"]), tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def market_session_state(now: datetime | None = None) -> dict[str, Any]:
    """Return active markets and the next region opening, using exchange timezones."""
    current = _as_brasilia(now)
    active = active_market_sessions(current)
    active_regions = {item["region"] for item in active}
    current_utc = current.astimezone(timezone.utc)
    upcoming: list[tuple[datetime, str, str]] = []

    for schedule in MARKET_SESSION_SCHEDULES:
        zone = ZoneInfo(schedule["timezone"])
        local_date = current.astimezone(zone).date()
        for offset in range(0, 5):
            session_date = local_date + timedelta(days=offset)
            if session_date.weekday() >= 5:
                continue
            start_utc, _ = _schedule_interval(schedule, session_date)
            if start_utc > current_utc and schedule["region"] not in active_regions:
                upcoming.append((start_utc, schedule["region"], schedule["market"]))

    upcoming.sort(key=lambda item: item[0])
    next_session = None
    if upcoming:
        next_at, region, market = upcoming[0]
        next_session = {
            "region": region,
            "market": market,
            "opens_at": next_at.astimezone(BR_TZ),
        }
    return {"active": active, "next": next_session}


def _session_windows(now: datetime) -> dict[str, list[dict[str, Any]]]:
    current_utc = now.astimezone(timezone.utc)
    windows: dict[str, list[dict[str, Any]]] = {region: [] for region in REGION_ORDER}

    for schedule in MARKET_SESSION_SCHEDULES:
        zone = ZoneInfo(schedule["timezone"])
        local_day = now.astimezone(zone).date()
        for offset in range(-2, 2):
            session_date = local_day + timedelta(days=offset)
            if session_date.weekday() >= 5:
                continue
            start, end = _schedule_interval(schedule, session_date)
            if end < current_utc - timedelta(hours=SESSION_HISTORY_HOURS) or start > current_utc:
                continue
            windows.setdefault(schedule["region"], []).append({
                "start": start,
                "end": end,
                "markets": [schedule["market"]],
            })

    merged: dict[str, list[dict[str, Any]]] = {}
    for region, intervals in windows.items():
        intervals.sort(key=lambda item: item["start"])
        groups: list[dict[str, Any]] = []
        for interval in intervals:
            if groups and interval["start"] <= groups[-1]["end"]:
                groups[-1]["end"] = max(groups[-1]["end"], interval["end"])
                groups[-1]["markets"].extend(interval["markets"])
            else:
                groups.append(dict(interval))
        merged[region] = groups
    return merged


def _normalize_candle_index(candles: pd.DataFrame) -> pd.DataFrame:
    frame = candles.copy()
    index = pd.DatetimeIndex(frame.index)
    if index.tz is None:
        index = index.tz_localize("UTC")
    else:
        index = index.tz_convert("UTC")
    frame.index = index
    return frame.sort_index()


def calculate_session_performance(
    candles: pd.DataFrame | None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Measure the latest observed session return for each series in the candles."""
    current = _as_brasilia(now)
    if candles is None or candles.empty:
        return []

    frame = _normalize_candle_index(candles)
    current_utc = current.astimezone(timezone.utc)
    windows = _session_windows(current)
    results: list[dict[str, Any]] = []

    for region in REGION_ORDER:
        past_windows = [item for item in windows.get(region, []) if item["start"] <= current_utc]
        if not past_windows:
            results.append({"region": region, "status": "ainda não abriu", "assets": {}})
            continue
        session = max(past_windows, key=lambda item: item["start"])
        active = current_utc < session["end"]
        observed_end = min(current_utc, session["end"])
        observed = frame.loc[(frame.index >= session["start"]) & (frame.index <= observed_end)]
        assets: dict[str, dict[str, Any]] = {}
        for label in frame.columns:
            values = pd.to_numeric(observed[label], errors="coerce").dropna()
            if len(values) < 2:
                assets[str(label)] = {"change": None, "unit": "bps" if "Treasury" in str(label) else "%"}
                continue
            initial, final = float(values.iloc[0]), float(values.iloc[-1])
            if initial <= 0:
                change = None
            elif "Treasury" in str(label):
                change = (final - initial) * 100.0
            else:
                change = (final / initial - 1.0) * 100.0
            assets[str(label)] = {
                "change": change,
                "unit": "bps" if "Treasury" in str(label) else "%",
                "partial": bool(values.index[0] > session["start"] + pd.Timedelta(minutes=7)),
            }

        results.append({
            "region": region,
            "start": session["start"].astimezone(BR_TZ),
            "end": session["end"].astimezone(BR_TZ),
            "date": session["end"].astimezone(BR_TZ).date(),
            "status": "aberta" if active else "encerrada",
            "markets": list(dict.fromkeys(session["markets"])),
            "assets": assets,
        })

    return results


def describe_session_performance(session: dict[str, Any]) -> str:
    """Produce a restrained, evidence-based plain-language session readout."""
    if not session.get("assets"):
        return "Sem candles suficientes nesta janela para resumir o movimento."
    assets = session["assets"]

    def move(label: str) -> float | None:
        value = assets.get(label, {}).get("change")
        return float(value) if value is not None else None

    sp = move("S&P 500")
    nasdaq = move("Nasdaq 100")
    dxy = move("DXY")
    treasury = move("Treasury 10Y")
    gold = move("Ouro")
    parts: list[str] = []
    if sp is not None and nasdaq is not None:
        if sp > 0.05 and nasdaq > 0.05:
            parts.append("S&P 500 e Nasdaq avançaram")
        elif sp < -0.05 and nasdaq < -0.05:
            parts.append("S&P 500 e Nasdaq recuaram")
        else:
            parts.append("índices tiveram direção mista ou variação curta")
    elif sp is not None:
        parts.append(f"S&P 500 {sp:+.2f}%")
    if dxy is not None:
        parts.append(f"DXY {dxy:+.2f}%")
    if treasury is not None:
        parts.append(f"Treasury 10Y {treasury:+.1f} bps")
    if gold is not None:
        parts.append(f"ouro {gold:+.2f}%")
    if not parts:
        return "Há candles na janela, mas sem variações suficientes para uma leitura cruzada."
    lead = " · ".join(parts)
    if sp is not None and nasdaq is not None and dxy is not None:
        if sp > 0.05 and nasdaq > 0.05 and dxy < -0.05:
            return f"{lead}. Combinação compatível com melhora do apetite por risco, sem inferir causalidade."
        if sp < -0.05 and nasdaq < -0.05 and dxy > 0.05:
            return f"{lead}. Combinação compatível com postura mais defensiva, sem inferir causalidade."
    return lead + "."
