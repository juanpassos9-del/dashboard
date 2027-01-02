"""Update only the shared economic-calendar state used by Streamlit."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EXECUTION = ROOT / "execution"
if str(EXECUTION) not in sys.path:
    sys.path.insert(0, str(EXECUTION))

load_dotenv(ROOT / ".env")

from execution.app_state_sync import get_service_client, sync_app_state_value
from execution.economic_calendar_pipeline import build_calendar_update


def _read_state(client, key: str):
    response = client.table("app_state").select("value").eq("key", key).limit(1).execute()
    return response.data[0]["value"] if response.data else None


def main() -> None:
    if not (
        os.getenv("SUPABASE_URL") or os.getenv("SUPABASE")
    ) or not (
        os.getenv("SUPABASE_SERVICE_ROLE") or os.getenv("SUPABASE_KEY") or os.getenv("SUPABASE_SERVICE")
    ):
        raise RuntimeError("Credenciais do Supabase ausentes no ambiente do coletor.")

    from execution.fetch_calendar import _fetch_biquote_calendar, _fetch_faireconomy_calendar
    from execution.fetch_official_us_calendar import fetch_official_us_calendar
    from execution.ibge_release_calendar import fetch_ibge_release_calendar

    client = get_service_client()
    cached = _read_state(client, "calendario_economico")
    history = _read_state(client, "calendario_economico_historico")
    prior_status = _read_state(client, "calendario_economico_status")
    official_us = _read_state(client, "calendario_economico_oficial_us")
    events, history_payload, status, success, official_us = build_calendar_update(
        cached,
        history,
        prior_status,
        biquote_fetch=lambda start, end: _fetch_biquote_calendar(start, end),
        fallback_fetch=_fetch_faireconomy_calendar,
        ibge_fetch=fetch_ibge_release_calendar,
        official_us_events=official_us,
        us_official_fetch=fetch_official_us_calendar,
    )

    sync_app_state_value("calendario_economico_status", status, client)
    if success:
        sync_app_state_value("calendario_economico", events, client)
    elif not cached:
        print("Calendário indisponível e sem snapshot anterior para preservar.")
    sync_app_state_value("calendario_economico_historico", history_payload, client)
    if official_us:
        sync_app_state_value("calendario_economico_oficial_us", official_us, client)

    print(
        "Calendário: state={state}, source={source}, events={count}, currencies={currencies}".format(
            state=status["state"],
            source=status["source"] or "sem fonte",
            count=len(events),
            currencies=",".join(status["currencies"]) or "nenhuma",
        )
    )
    if not success:
        raise RuntimeError("Fontes de calendário indisponíveis; último snapshot foi preservado.")


if __name__ == "__main__":
    main()
