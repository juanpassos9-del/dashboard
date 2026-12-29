import pytest

from execution.bls_macro_data import BLS_SERIES, build_bls_snapshot


def _row(year, month, value):
    return {
        "year": str(year),
        "period": f"M{month:02d}",
        "periodName": f"Month {month}",
        "value": str(value),
    }


def test_build_snapshot_sorts_observations_and_computes_monthly_and_annual_changes():
    payload = {
        "status": "REQUEST_SUCCEEDED",
        "Results": {
            "series": [
                {
                    "seriesID": "CUSR0000SA0",
                    "data": [
                        _row(2025, 2, 310),
                        _row(2026, 2, 320),
                        _row(2026, 1, 319),
                        {"year": "2025", "period": "M13", "value": "999"},
                    ],
                }
            ]
        },
    }

    snapshot = build_bls_snapshot(payload)
    row = snapshot["series"][0]

    assert row["period"] == "2026-02"
    assert row["month_change"] == pytest.approx(100 * (320 / 319 - 1))
    assert row["year_change"] == pytest.approx(100 * (320 / 310 - 1))
    assert [item["date"] for item in row["observations"]] == ["2025-02", "2026-01", "2026-02"]


def test_level_and_percentage_point_series_keep_native_units():
    payload = {
        "status": "REQUEST_SUCCEEDED",
        "Results": {
            "series": [
                {"seriesID": "LNS14000000", "data": [_row(2025, 1, 4.1), _row(2025, 2, 4.3)]},
                {"seriesID": "CES0000000001", "data": [_row(2025, 1, 159000), _row(2025, 2, 159100)]},
            ]
        },
    }

    rows = {row["series_id"]: row for row in build_bls_snapshot(payload)["series"]}
    assert rows["LNS14000000"]["month_change"] == pytest.approx(0.2)
    assert rows["CES0000000001"]["month_change"] == 100
    assert rows["CES0000000001"]["change_kind"] == "level_thousands"


def test_missing_series_are_reported_without_fabricating_observations():
    payload = {
        "status": "REQUEST_SUCCEEDED",
        "Results": {"series": [{"seriesID": "WPUFD4", "data": [_row(2026, 1, 159.1)]}]},
    }

    snapshot = build_bls_snapshot(payload)
    assert len(snapshot["series"]) == 1
    assert snapshot["series"][0]["series_id"] == "WPUFD4"
    assert "CUSR0000SA0" in snapshot["missing_series"]
    assert set(BLS_SERIES).issuperset(snapshot["missing_series"])


def test_unsuccessful_api_response_raises_clear_error():
    try:
        build_bls_snapshot({"status": "REQUEST_FAILED", "message": ["Rate limit"]})
    except ValueError as exc:
        assert "Rate limit" in str(exc)
    else:
        raise AssertionError("Expected BLS API failure to raise ValueError")
