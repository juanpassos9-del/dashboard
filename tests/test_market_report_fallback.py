from datetime import datetime
from zoneinfo import ZoneInfo

import execution.market_report as market_report


def test_report_input_prefers_newer_or_explicit_dashboard_snapshot():
    remote = {"metadata": {"generated_at_utc": "2026-10-14T12:00:00+00:00"}, "value": "remote"}
    local = {"metadata": {"generated_at_utc": "2026-10-14T13:00:00+00:00"}, "value": "local"}

    assert market_report._latest_report_snapshot(remote, local) is local
    assert market_report._report_input_snapshot(
        "mercados_globais", "mercados_globais.json", {"mercados_globais.json": {"value": "fresh"}}
    ) == {"value": "fresh"}


def test_released_calendar_event_reports_surprise_without_claiming_price_reaction():
    lines = market_report._calendar_scenario_lines([{
        "time": "09:00", "currency": "USD", "impact": "HIGH", "event": "CPI y/y",
        "actual": "3.2%", "forecast": "3.0%", "previous": "2.9%",
    }])

    assert "atual 3.2% vs. consenso 3.0%" in lines[0]
    assert "reação de preço não é atribuída" in lines[0]
    assert "Acima: hawkish" not in lines[0]


def test_market_report_uses_local_fallback_when_ai_fails(monkeypatch, tmp_path):
    now = datetime(2026, 10, 14, 14, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    date_str = now.strftime("%Y-%m-%d")
    monkeypatch.setenv("GOOGLE_API_KEY", "configured")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(market_report, "_now_local", lambda: now)
    monkeypatch.setattr(market_report, "get_report_slot", lambda *_args, **_kwargs: "tarde")
    monkeypatch.setattr(market_report, "load_daily_reports", lambda _date: {"date": date_str, "reports": []})
    monkeypatch.setattr(market_report, "_load_json_file", lambda *_args: {})
    monkeypatch.setattr(market_report, "_load_app_state_value", lambda _key, default: default)
    monkeypatch.setattr(market_report, "fetch_all_news", lambda **_kwargs: [])
    monkeypatch.setattr(market_report, "_load_calendar_events_for_report", lambda *_args: ([], "fixture"))
    monkeypatch.setattr(market_report, "_asset_snapshot", lambda _data: {})
    monkeypatch.setattr(market_report, "_market_regime", lambda _snapshot: {})
    monkeypatch.setattr(market_report, "_market_context_lines", lambda *_args: [])
    monkeypatch.setattr(market_report, "_market_implications", lambda *_args: [])
    monkeypatch.setattr(market_report, "_generate_ai_report_text", lambda _prompt: (_ for _ in ()).throw(RuntimeError("Gemini 503")))
    import execution.market_report_context as report_context

    monkeypatch.setattr(report_context, "render_local_report", lambda *_args: "Relatorio local operacional de teste")
    monkeypatch.setattr(market_report, "DAILY_REPORT_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setattr(market_report, "LATEST_REPORT_FILE", str(tmp_path / "latest.json"))

    import execution.yield_curve_regime as yield_curve_regime

    monkeypatch.setattr(yield_curve_regime, "analyze_yield_curve_regime", lambda _data: {})
    report = market_report.generate_market_report(force=True)

    assert report["report"] == "Relatorio local operacional de teste"
    assert report["provider"] == "Local/fallback (IA indisponivel)"
    assert report["schema_version"] == "page_intelligence_v2"
    assert "Gemini 503" in report["fallback_errors"][0]
