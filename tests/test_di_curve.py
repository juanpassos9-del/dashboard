from datetime import datetime, timedelta, timezone

from execution.di_curve import (
    di_curve_history_references,
    di_curve_representatives,
    extract_di_contracts,
    make_di_curve_history_snapshot,
    merge_di_curve_history,
)


NOW = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)


def _contract(number: int, *, age_minutes: int = 5) -> dict:
    month_codes = "FGHJKMNQUVXZ"
    year = 2027 + number // 12
    month = number % 12 + 1
    maturity = f"{year}-{month:02d}-01"
    timestamp = (NOW - timedelta(minutes=age_minutes)).isoformat()
    return {
        "symbol": f"DI1{month_codes[month - 1]}{year % 100:02d}",
        "rate": 12.0 + number / 100,
        "change": 0.25,
        "maturity": maturity,
        "source_timestamp": timestamp,
    }


def test_full_curve_prefers_shared_contract_variable_and_sorts_by_maturity():
    full_curve = [_contract(index) for index in range(40)]
    global_data = {
        "di_curve": full_curve,
        "categories": {"🇧🇷 DI FUTURO": full_curve[:6]},
    }

    result = extract_di_contracts(global_data, now=NOW)

    assert len(result) == 40
    assert result[0]["maturity_date"] == "2027-01-01"
    assert result[-1]["maturity_date"] == "2030-04-01"
    assert all(row["market_status"] == "fresh" for row in result)
    references = di_curve_representatives(result, fresh_only=True)
    assert references["front"]["maturity_date"] == result[0]["maturity_date"]
    assert references["long"]["maturity_date"] == result[-1]["maturity_date"]


def test_old_or_unknown_quotes_are_not_classified_as_fresh():
    rows = [
        {
            "symbol": "DI1F27",
            "rate": 13.0,
            "maturity": "01/01/2027",
            "source_timestamp": "2026-10-12T10:00:00+00:00",
        },
        {
            "symbol": "DI1F28",
            "rate": 12.8,
            "maturity": "01/01/2028",
            "timestamp_type": "retrieved_at",
            "source_timestamp": NOW.isoformat(),
            "market_delay_seconds": None,
        },
    ]

    result = extract_di_contracts({"contracts": rows}, now=NOW)

    assert [row["market_status"] for row in result] == ["stale", "unknown"]


def test_invalid_and_expired_rows_are_excluded():
    rows = [
        {"symbol": "DI1F26", "rate": 14.0, "maturity": "01/01/2026"},
        {"symbol": "DI1F27", "rate": "nan", "maturity": "01/01/2027"},
        {"symbol": "NOTDI", "rate": 12.0, "maturity": "01/01/2027"},
        {"symbol": "DI1F28", "rate": 12.5, "maturity": "01/01/2028"},
    ]

    result = extract_di_contracts({"contracts": rows}, now=NOW)

    assert [row["symbol"] for row in result] == ["DI1F28"]


def test_curve_history_snapshot_keeps_only_fresh_contracts():
    source = {"di_curve": [
        {**_contract(0, age_minutes=5), "maturity": "2027-01-01"},
        {**_contract(1, age_minutes=45), "maturity": "2027-02-01"},
    ]}

    snapshot = make_di_curve_history_snapshot(source, captured_at=NOW)

    assert snapshot is not None
    assert [row["symbol"] for row in snapshot["contracts"]] == [_contract(0)["symbol"]]
    assert snapshot["date"] == "2026-10-12"


def test_curve_history_replaces_day_and_selects_prior_day_and_prior_week():
    def snapshot(day: str, time: str, rate: float) -> dict:
        return {
            "date": day,
            "captured_at": f"{day}T{time}:00+00:00",
            "contracts": [{"symbol": "DI1F27", "rate": rate}],
        }

    history = {}
    for item in (
        snapshot("2026-10-02", "18:00", 12.1),
        snapshot("2026-10-09", "18:00", 12.4),
        snapshot("2026-10-12", "10:00", 12.6),
        snapshot("2026-10-12", "15:00", 12.7),
    ):
        history = merge_di_curve_history(history, item)

    prior_day, prior_week = di_curve_history_references(history, as_of=NOW.date())

    assert len(history["snapshots"]) == 3
    assert prior_day["date"] == "2026-10-09"
    assert prior_day["contracts"][0]["rate"] == 12.4
    assert prior_week["date"] == "2026-10-09"
