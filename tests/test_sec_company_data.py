import pytest

from execution.sec_company_data import (
    SEC_COMPANIES,
    SEC_COMPANYFACTS_URL,
    SEC_TERMINAL_US_COMPANIES,
    SEC_SUBMISSIONS_URL,
    _latest_filings,
    _metric_snapshot,
    fetch_sec_company_data,
    validate_sec_user_agent,
)


def test_sec_user_agent_requires_contact_email():
    assert validate_sec_user_agent("TTS Terminal contact: dev@example.com")
    with pytest.raises(ValueError, match="SEC_USER_AGENT"):
        validate_sec_user_agent("TTS Terminal")


def test_latest_filings_builds_official_link_and_filters_forms():
    payload = {"filings": {"recent": {
        "form": ["8-K", "4", "10-Q"],
        "filingDate": ["2026-05-01", "2026-05-02", "2026-04-28"],
        "reportDate": ["2026-04-30", "", "2026-03-31"],
        "accessionNumber": ["0000320193-26-000001", "0000320193-26-000002", "0000320193-26-000003"],
        "primaryDocument": ["aapl-20260430.htm", "form4.htm", "aapl-20260331.htm"],
    }}}

    rows = _latest_filings(payload, "0000320193")
    assert [row["form"] for row in rows] == ["8-K", "10-Q"]
    assert rows[0]["url"].endswith("/000032019326000001/aapl-20260430.htm")


def test_metric_snapshot_uses_annual_facts_and_computes_yoy_change():
    payload = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            {"form": "10-K", "fp": "FY", "fy": 2025, "start": "2024-09-29", "end": "2025-09-27", "filed": "2025-10-28", "val": 120},
            {"form": "10-K", "fp": "FY", "fy": 2024, "start": "2023-10-01", "end": "2024-09-28", "filed": "2024-10-30", "val": 100},
            {"form": "10-Q", "fp": "Q3", "start": "2025-06-29", "end": "2025-09-27", "filed": "2025-10-28", "val": 35},
        ]}},
        "NetIncomeLoss": {"units": {"USD": [
            {"form": "10-K", "fp": "FY", "fy": 2025, "start": "2024-09-29", "end": "2025-09-27", "filed": "2025-10-28", "val": 24},
        ]}},
    }}}

    snapshot = _metric_snapshot(payload)
    assert snapshot["revenue"]["value_usd"] == 120
    assert snapshot["revenue"]["change_yoy_pct"] == pytest.approx(20)
    assert snapshot["net_income"]["change_yoy_pct"] is None
    assert snapshot["assets"] is None


class _FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        cik = url.split("CIK")[-1].split(".")[0]
        if "/submissions/" in url:
            return _FakeResponse({"filings": {"recent": {"form": [], "filingDate": []}}})
        return _FakeResponse({"entityName": cik, "facts": {"us-gaap": {}}})


def test_fetch_requests_submissions_and_facts_for_each_company_with_rate_delay():
    session = _FakeSession()
    pauses = []
    result = fetch_sec_company_data(
        "TTS Terminal contact: dev@example.com",
        session=session,
        delay_seconds=0.12,
        sleep=pauses.append,
    )

    assert len(result["companies"]) == len(SEC_COMPANIES)
    assert len(session.calls) == 2 * len(SEC_COMPANIES)
    assert len(pauses) == len(session.calls) - 1
    assert all(call[1]["headers"]["User-Agent"].endswith("dev@example.com") for call in session.calls)
    assert session.calls[0][0] == SEC_SUBMISSIONS_URL.format(cik=SEC_COMPANIES[0]["cik"])
    assert session.calls[1][0] == SEC_COMPANYFACTS_URL.format(cik=SEC_COMPANIES[0]["cik"])


def test_sec_adapter_can_fetch_an_expanded_universe_without_submissions():
    session = _FakeSession()
    selected = SEC_TERMINAL_US_COMPANIES[:2]

    result = fetch_sec_company_data(
        "TTS Terminal contact: dev@example.com",
        session=session,
        delay_seconds=0,
        company_universe=selected,
        include_filings=False,
    )

    assert [company["symbol"] for company in result["companies"]] == ["AAPL", "MSFT"]
    assert len(session.calls) == 2
    assert all("/submissions/" not in call[0] for call in session.calls)
    assert all("annual_history" in company for company in result["companies"])
