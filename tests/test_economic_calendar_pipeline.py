from datetime import datetime
from zoneinfo import ZoneInfo

from execution.economic_calendar_pipeline import build_calendar_update


BR_TZ = ZoneInfo("America/Sao_Paulo")


def test_builds_us_brazil_and_official_ibge_events_in_one_snapshot():
    now = datetime(2027, 1, 2, 9, 0, tzinfo=BR_TZ)
    calls = {}

    def fetch_biquote(start, end):
        calls["window"] = (start, end)
        return [
            {"date": "2027-01-05", "time": "10:00", "currency": "USD", "event": "JOLTS", "impact": "HIGH", "source": "biquote"},
            {"date": "2027-01-05", "time": "10:00", "currency": "USD", "event": "CPI", "impact": "HIGH", "source": "biquote"},
            {"date": "2027-01-06", "time": "09:00", "currency": "BRL", "event": "Produção industrial", "impact": "MEDIUM", "source": "biquote"},
        ]

    def fetch_ibge(*, today):
        assert today == now.date()
        return [
            {"date": "2027-01-07", "time": "09:00", "currency": "BRL", "event": "IPCA", "impact": "HIGH", "official_release": True, "source": "IBGE"}
        ]

    events, history, status, success, official_us = build_calendar_update(
        [], {}, {}, now=now, biquote_fetch=fetch_biquote, ibge_fetch=fetch_ibge
    )

    assert success is True
    assert calls["window"] == ("2026-12-26", "2027-04-02")
    assert {event["currency"] for event in events} == {"USD", "BRL"}
    assert {event["event"] for event in events} >= {"JOLTS", "CPI"}
    assert any(event["event"] == "IPCA" and event.get("official_release") for event in events)
    assert status["state"] == "ok"
    assert history["ibge_calendar_status"] == "ok:1"
    assert any(event["event"] == "IPCA" for event in history["events"])
    assert official_us == []


def test_fallback_keeps_cached_brazil_rows_and_marks_snapshot_degraded():
    now = datetime(2027, 1, 2, 9, 0, tzinfo=BR_TZ)
    cached = [
        {"date": "2027-01-05", "time": "09:00", "currency": "BRL", "event": "IPCA", "impact": "HIGH", "source": "IBGE"},
        {"date": "2027-01-05", "time": "09:00", "currency": "EUR", "event": "Excluded", "impact": "LOW"},
    ]

    def fail_biquote(*_args):
        raise RuntimeError("provider down")

    events, _, status, success, _ = build_calendar_update(
        cached,
        {},
        {"last_success_at": "2027-01-01T09:00:00-03:00"},
        now=now,
        biquote_fetch=fail_biquote,
        fallback_fetch=lambda: [
            {"date": "2027-01-06", "time": "10:00", "currency": "USD", "event": "Payrolls", "impact": "HIGH"}
        ],
    )

    assert success is True
    assert {event["currency"] for event in events} == {"USD", "BRL"}
    assert {event["event"] for event in events} == {"IPCA", "Payrolls"}
    assert status["state"] == "degraded"
    assert status["last_success_at"] == "2027-01-02T09:00:00-03:00"


def test_preserves_last_valid_snapshot_when_all_sources_fail():
    now = datetime(2027, 1, 2, 9, 0, tzinfo=BR_TZ)
    cached = [{"date": "2027-01-05", "time": "09:00", "currency": "BRL", "event": "IPCA", "impact": "HIGH"}]

    def fail(*_args):
        raise RuntimeError("provider down")

    events, _, status, success, _ = build_calendar_update(
        cached, {}, {"last_success_at": "2027-01-01T09:00:00-03:00"},
        now=now, biquote_fetch=fail, fallback_fetch=fail,
    )

    assert success is False
    assert events == cached
    assert status["state"] == "stale"
    assert status["last_success_at"] == "2027-01-01T09:00:00-03:00"


def test_does_not_refetch_ibge_until_its_daily_refresh_window():
    now = datetime(2027, 1, 2, 9, 0, tzinfo=BR_TZ)
    history = {
        "events": [],
        "ibge_calendar_updated_at": "2027-01-02T08:00:00-03:00",
        "ibge_calendar_status": "ok:10",
    }
    ibge_calls = []

    events, _, status, success, _ = build_calendar_update(
        [], history, {}, now=now,
        biquote_fetch=lambda *_args: [{"date": "2027-01-05", "time": "10:00", "currency": "USD", "event": "JOLTS", "impact": "HIGH"}],
        ibge_fetch=lambda **_kwargs: ibge_calls.append(True) or [],
    )

    assert success is True
    assert events
    assert not ibge_calls
    assert status["ibge_status"] == "ok:10"


def test_adds_official_us_schedule_without_inventing_a_release_time():
    now = datetime(2027, 1, 2, 9, 0, tzinfo=BR_TZ)
    events, _, status, success, official_us = build_calendar_update(
        [], {}, {}, now=now,
        biquote_fetch=lambda *_args: [{"date": "2027-01-05", "time": "10:00", "currency": "USD", "event": "JOLTS", "impact": "HIGH"}],
        us_official_fetch=lambda **_kwargs: {
            "events": [{
                "date": "2027-01-26", "time": "", "currency": "USD", "event": "FOMC meeting",
                "impact": "HIGH", "official_release": True, "source": "Federal Reserve",
            }],
            "sources": ["Federal Reserve"],
            "errors": [],
        },
    )

    meeting = next(event for event in events if event["event"] == "FOMC meeting")
    assert success is True
    assert meeting["time"] == ""
    assert meeting["official_release"] is True
    assert len(official_us) == 1
    assert official_us[0]["event"] == meeting["event"]
    assert status["us_official_status"] == "ok"
