from datetime import datetime, timezone

import pytest

from execution.di_market_intelligence import (
    analyze_di_curve_intelligence,
    capture_di_curve_snapshot,
)


NOW = datetime(2026, 12, 27, 12, 5, tzinfo=timezone.utc)


def _contract(symbol, maturity, rate, source_time, status="fresh", source="InfoMoney DI"):
    return {
        "symbol": symbol,
        "maturity_date": maturity,
        "rate": rate,
        "source_timestamp": source_time,
        "market_status": status,
        "source": source,
    }


def _previous(rates, *, source="InfoMoney DI", captured_at="2026-12-27T12:01:00+00:00"):
    contracts = [
        _contract("DI1F27", "2027-01-01", rates[0], "2026-12-27T12:00:00+00:00", source=source),
        _contract("DI1F28", "2028-01-01", rates[1], "2026-12-27T12:00:00+00:00", source=source),
        _contract("DI1F29", "2029-01-01", rates[2], "2026-12-27T12:00:00+00:00", source=source),
    ]
    return capture_di_curve_snapshot(
        contracts,
        observed_at=datetime.fromisoformat(captured_at),
    )


def _current(rates, *, source="InfoMoney DI", source_time="2026-12-27T12:04:00+00:00"):
    return [
        _contract("DI1F27", "2027-01-01", rates[0], source_time, source=source),
        _contract("DI1F28", "2028-01-01", rates[1], source_time, source=source),
        _contract("DI1F29", "2029-01-01", rates[2], source_time, source=source),
    ]


def test_current_curve_reports_shape_slope_level_and_observed_curvature():
    result = analyze_di_curve_intelligence(_current([12.0, 13.5, 14.0]), now=NOW)

    assert result["shape"] == "Ascendente"
    assert result["slope_pp"] == pytest.approx(2.0)
    assert result["level_pp"] == pytest.approx(13.1666667)
    assert result["curvature_pp"] == pytest.approx(0.501368)
    assert result["temporal"]["label"] == "Aguardando histórico comparável"


def test_fresh_same_source_quotes_classify_bear_steepening():
    previous = _previous([12.0, 13.0, 14.0])
    result = analyze_di_curve_intelligence(
        _current([12.02, 13.08, 14.15]),
        previous_snapshot=previous,
        now=NOW,
    )

    assert result["temporal"]["label"].startswith("Bear steepening")
    assert result["temporal"]["slope_change_pp"] == pytest.approx(0.13)


def test_fresh_same_source_quotes_classify_bull_flattening():
    previous = _previous([12.0, 13.0, 14.0])
    result = analyze_di_curve_intelligence(
        _current([11.97, 12.95, 13.85]),
        previous_snapshot=previous,
        now=NOW,
    )

    assert result["temporal"]["label"].startswith("Bull flattening")
    assert result["temporal"]["slope_change_pp"] == pytest.approx(-0.12)


def test_temporal_regime_requires_same_source_and_new_market_timestamps():
    previous = _previous([12.0, 13.0, 14.0])
    changed_source = analyze_di_curve_intelligence(
        _current([12.02, 13.08, 14.15], source="CSV DI Futuro"),
        previous_snapshot=previous,
        now=NOW,
    )
    unchanged_timestamp = analyze_di_curve_intelligence(
        _current([12.02, 13.08, 14.15], source_time="2026-12-27T12:00:00+00:00"),
        previous_snapshot=previous,
        now=NOW,
    )

    assert changed_source["temporal"]["label"] == "Aguardando histórico comparável"
    assert unchanged_timestamp["temporal"]["label"] == "Aguardando histórico comparável"


def test_stale_quotes_allow_last_observed_shape_but_suspend_temporal_regime():
    rows = _current([12.0, 13.0, 14.0])
    for row in rows:
        row["market_status"] = "stale"

    result = analyze_di_curve_intelligence(rows, now=NOW)

    assert result["available"]
    assert result["basis"] == "last_observed"
    assert result["fresh_count"] == 0
    assert result["observed_count"] == 3
    assert result["shape"] == "Ascendente"
    assert result["minimum"]["symbol"] == "DI1F27"
    assert result["maximum"]["symbol"] == "DI1F29"
    assert result["temporal"]["label"] == "Regime temporal suspenso · sem cotações frescas"


def test_one_fresh_contract_is_not_mixed_into_stale_curve():
    rows = _current([12.0, 13.0, 14.0])
    rows[0]["market_status"] = "fresh"
    rows[1]["market_status"] = "stale"
    rows[2]["market_status"] = "stale"

    result = analyze_di_curve_intelligence(rows, now=NOW)

    assert result["basis"] == "last_observed"
    assert result["observed_count"] == 2
    assert result["front"]["symbol"] == "DI1F28"
    assert result["temporal"]["slope_change_pp"] is None
