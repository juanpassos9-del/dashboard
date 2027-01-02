import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from bs4 import BeautifulSoup


IMPACT_LABELS = {
    "HIGH": "Alto",
    "MEDIUM": "Medio",
    "LOW": "Baixo",
}


def _events_to_dataframe(events):
    """Converte o JSON semanal em DataFrame compativel com os dashboards legados."""
    rows = []
    for event in events:
        rows.append({
            "Data": event.get("date", ""),
            "Horário": event.get("time", ""),
            "País": event.get("currency", "???"),
            "Evento": event.get("event", "Evento"),
            "Impacto": IMPACT_LABELS.get(event.get("impact", ""), event.get("impact", "")),
            "Atual": event.get("actual", "---"),
            "Previsão": event.get("forecast", "---"),
            "Anterior": event.get("previous", "---"),
        })
    return pd.DataFrame(rows)


def _impact_from_bull_count(bull_count):
    if bull_count >= 3:
        return "HIGH"
    if bull_count == 2:
        return "MEDIUM"
    return "LOW"


def _impact_from_investing_cell(cell):
    """Classifica impacto pela escala oficial de touros do Investing."""
    if not cell:
        return "LOW", 1

    data_key = cell.get("data-img_key", "")
    if data_key.startswith("bull"):
        try:
            bull_count = int(data_key.replace("bull", ""))
            return _impact_from_bull_count(bull_count), bull_count
        except ValueError:
            pass

    bull_count = len(cell.select(".grayFullBullishIcon, .fullBullishIcon"))
    if bull_count:
        return _impact_from_bull_count(bull_count), bull_count

    return _impact_from_investing_title(cell.get("title", "")), 1


def _impact_from_investing_title(title):
    title = (title or "").lower()
    if "high" in title:
        return "HIGH"
    if "moderate" in title or "medium" in title or "moderada" in title:
        return "MEDIUM"
    if "low" in title or "baixa" in title:
        return "LOW"
    return "LOW"


def _impact_icon(impact):
    if impact == "HIGH":
        return "🔴"
    if impact == "MEDIUM":
        return "🟡"
    return "⚪"


def _investing_request(base_url, language="pt-BR", date_from=None, date_to=None, country_ids=None):
    url = f"{base_url}/economic-calendar/Service/getCalendarFilteredData"
    session = requests.Session()
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    )
    session.headers.update({
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": f"{language},pt;q=0.9,en-US;q=0.8,en;q=0.7",
    })
    session.get(f"{base_url}/economic-calendar/", timeout=12)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": f"{language},pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": base_url,
        "Referer": f"{base_url}/economic-calendar/",
    }
    payload = {
        "country[]": country_ids or ["5", "4", "17", "72", "35", "25", "6", "12", "37", "26", "10", "14", "48", "32"],
        "importance[]": ["1", "2", "3"],
        "timeZone": "12",
        "timeFilter": "timeOnly",
        "currentTab": "custom" if date_from and date_to else "today",
        "limit_from": "0",
    }
    if date_from and date_to:
        payload["dateFrom"] = str(date_from)
        payload["dateTo"] = str(date_to)

    response = session.post(url, headers=headers, data=payload, timeout=20)
    response.raise_for_status()
    return response.json()


def _parse_investing_calendar(payload_json):
    soup = BeautifulSoup(payload_json.get("data", ""), "html.parser")
    events = []
    for row in soup.select("tr.js-event-item"):
        cols = [cell.get_text(" ", strip=True) for cell in row.select("td")]
        if len(cols) < 7:
            continue
        event_datetime = row.get("data-event-datetime", "")
        date_part = event_datetime[:10].replace("/", "-") if event_datetime else ""
        time_part = cols[0] or (event_datetime[11:16] if len(event_datetime) >= 16 else "")
        impact, bull_count = _impact_from_investing_cell(row.select_one("td.sentiment"))
        events.append({
            "date": date_part,
            "time": time_part,
            "currency": cols[1].strip() or "???",
            "event": cols[3].strip() or "Evento",
            "impact": impact,
            "bull_count": bull_count,
            "impact_source": "Investing touros",
            "icon": _impact_icon(impact),
            "actual": cols[4].strip() or "---",
            "forecast": cols[5].strip() or "---",
            "previous": cols[6].strip() or "---",
            "source": "Investing.com",
        })
    events.sort(key=lambda item: (item["date"], item["time"]))
    return events


def _fetch_investing_calendar(date_from=None, date_to=None, country_ids=None):
    """Busca calendario no Investing.com, que inclui Atual/Projecao/Anterior."""
    last_error = None
    payload_json = None
    for base_url, language in [
        ("https://br.investing.com", "pt-BR"),
        ("https://www.investing.com", "en-US"),
    ]:
        try:
            payload_json = _investing_request(base_url, language, date_from, date_to, country_ids)
            break
        except Exception as e:
            last_error = e
    if payload_json is None:
        raise last_error or RuntimeError("Investing.com indisponivel.")

    return _parse_investing_calendar(payload_json)


def _format_biquote_calendar_value(value, unit="", multiplier="", digits=2):
    if value is None or isinstance(value, str) and not value.strip():
        return "---"
    try:
        number = float(value)
        if not math.isfinite(number):
            return "---"
    except (TypeError, ValueError, OverflowError):
        return str(value).strip()

    try:
        precision = min(6, max(0, int(digits)))
    except (TypeError, ValueError, OverflowError):
        precision = 2
    rendered = f"{number:.{precision}f}".replace(".", ",")
    multiplier_suffix = {
        "thousands": "K",
        "millions": "M",
        "billions": "B",
    }.get(str(multiplier or "").strip().casefold())
    if multiplier_suffix:
        return f"{rendered}{multiplier_suffix}"
    if str(unit or "").strip().casefold() == "percent":
        return f"{rendered}%"
    return rendered


def _parse_biquote_calendar(payload):
    """Normalize biquote's documented calendar schema to the dashboard shape."""
    if isinstance(payload, dict):
        payload = payload.get("events") or payload.get("value") or []
    if not isinstance(payload, list):
        raise ValueError("Resposta inesperada do calendario biquote.")

    events = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_time = str(item.get("time") or "").strip()
        try:
            event_dt = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            if event_dt.tzinfo is None:
                event_dt = event_dt.replace(tzinfo=ZoneInfo("UTC"))
            local_dt = event_dt.astimezone(ZoneInfo("America/Sao_Paulo"))
        except ValueError:
            continue

        unit = str(item.get("unit") or "")
        multiplier = str(item.get("multiplier") or "")
        digits = item.get("digits", 2)
        events.append({
            "date": local_dt.strftime("%Y-%m-%d"),
            "time": local_dt.strftime("%H:%M") if str(item.get("timeMode") or "exact").casefold() == "exact" else "",
            "currency": str(item.get("currency") or item.get("countryCode") or "???").upper(),
            "country": str(item.get("countryCode") or ""),
            "event": str(item.get("name") or "Evento"),
            "impact": str(item.get("importance") or "low").upper(),
            "actual": _format_biquote_calendar_value(item.get("actual"), unit, multiplier, digits),
            "forecast": _format_biquote_calendar_value(item.get("forecast"), unit, multiplier, digits),
            "previous": _format_biquote_calendar_value(item.get("previous"), unit, multiplier, digits),
            "source": "biquote",
            "actual_source": "biquote" if item.get("actual") is not None else "",
            "forecast_source": "biquote" if item.get("forecast") is not None else "",
            "revised_previous": _format_biquote_calendar_value(item.get("revisedPrevious"), unit, multiplier, digits),
            "source_url": str(item.get("sourceUrl") or ""),
            "provider_event_id": str(item.get("id") or ""),
            "event_type": str(item.get("type") or ""),
            "unit": unit,
            "multiplier": multiplier,
            "digits": digits,
            "time_mode": str(item.get("timeMode") or "exact"),
        })
    events.sort(key=lambda item: (item["date"], item["time"] or "99:99", item["currency"], item["event"]))
    return events


def _fetch_biquote_calendar(date_from=None, date_to=None):
    """Fetch public US/Brazil calendar events for an explicit date window."""
    params = {"countries": "US,BR", "limit": 500}
    if date_from:
        params["from"] = str(date_from)
    if date_to:
        params["to"] = str(date_to)
    response = requests.get(
        "https://biquote.io/api/calendar",
        params=params,
        timeout=15,
    )
    response.raise_for_status()
    return _parse_biquote_calendar(response.json())


def fetch_investing_calendar_range(date_from, date_to, country_ids=None):
    """Fetches past economic-calendar rows for one bounded date interval."""
    return _fetch_investing_calendar(
        date_from=date_from,
        date_to=date_to,
        country_ids=country_ids or ["32"],
    )


def _fetch_faireconomy_calendar():
    """Fallback ForexFactory/Faireconomy; geralmente nao inclui Atual."""
    url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    response = requests.get(url, timeout=10)
    all_events_raw = response.json()

    processed_events = []
    for event in all_events_raw:
        impact = event.get("impact", "").upper()
        event_dt = datetime.fromisoformat(event["date"]).astimezone(ZoneInfo("America/Sao_Paulo"))
        date_part = event_dt.strftime("%Y-%m-%d")
        time_part = event_dt.strftime("%H:%M")

        processed_events.append({
            "date": date_part,
            "time": time_part,
            "currency": event.get("country", "???"),
            "event": event.get("title", "Evento"),
            "impact": impact,
            "icon": _impact_icon(impact),
            "previous": event.get("previous", "---"),
            "forecast": event.get("forecast", "---"),
            "actual": event.get("actual", "---"),
            "source": "ForexFactory/Faireconomy",
        })

    processed_events.sort(key=lambda x: (x["date"], x["time"]))
    return processed_events


def fetch_economic_calendar(save_file=True):
    try:
        processed_events = _fetch_investing_calendar()
        if not processed_events:
            raise ValueError("Investing.com retornou calendario vazio.")
    except Exception as e:
        print(f"Erro ao buscar calendario Investing.com: {e}")
        try:
            processed_events = _fetch_faireconomy_calendar()
        except Exception as fallback_error:
            print(f"Erro ao buscar calendario semanal: {fallback_error}")
            return _events_to_dataframe([])

    if save_file:
        try:
            with open("calendario_economico.json", "w", encoding="utf-8") as f:
                json.dump(processed_events, f, ensure_ascii=False)
        except Exception as e:
            print(f"Erro ao salvar calendario: {e}")

    return _events_to_dataframe(processed_events)


if __name__ == "__main__":
    fetch_economic_calendar()
