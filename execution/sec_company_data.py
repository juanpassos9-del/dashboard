"""Small, on-demand SEC EDGAR adapter for the tracked US mega-cap universe."""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

import requests


SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_COMPANIES: tuple[dict[str, str], ...] = (
    {"symbol": "AAPL", "name": "Apple", "cik": "0000320193"},
    {"symbol": "MSFT", "name": "Microsoft", "cik": "0000789019"},
    {"symbol": "NVDA", "name": "NVIDIA", "cik": "0001045810"},
    {"symbol": "AMZN", "name": "Amazon", "cik": "0001018724"},
    {"symbol": "GOOGL", "name": "Alphabet", "cik": "0001652044"},
    {"symbol": "META", "name": "Meta Platforms", "cik": "0001326801"},
    {"symbol": "TSLA", "name": "Tesla", "cik": "0001318605"},
)
SEC_FACTS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "assets": ("Assets",),
}
SEC_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A"}
_CONTACT_EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)


def validate_sec_user_agent(user_agent: str | None) -> str:
    value = str(user_agent or "").strip()
    if not value or not _CONTACT_EMAIL.search(value):
        raise ValueError("Configure SEC_USER_AGENT com o nome do app e um e-mail de contato válido.")
    return value


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _annual_facts(companyfacts: dict[str, Any], fact_names: tuple[str, ...]) -> list[dict[str, Any]]:
    taxonomy = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    for fact_name in fact_names:
        fact = taxonomy.get(fact_name)
        if not isinstance(fact, dict):
            continue
        units = fact.get("units") or {}
        entries = units.get("USD") or []
        rows = []
        for entry in entries:
            if entry.get("form") not in {"10-K", "10-K/A", "10-KT"} or entry.get("fp") != "FY":
                continue
            value = _finite_number(entry.get("val"))
            if value is None or not entry.get("end"):
                continue
            start = entry.get("start")
            if fact_name != "Assets" and not start:
                continue
            rows.append({
                "period_end": str(entry["end"]),
                "filed": str(entry.get("filed") or ""),
                "fy": _finite_number(entry.get("fy")),
                "value": value,
                "start": str(start) if start else None,
                "tag": fact_name,
            })
        if rows:
            rows.sort(key=lambda row: (row["period_end"], row["filed"]))
            return rows
    return []


def _metric_snapshot(companyfacts: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    output: dict[str, dict[str, Any] | None] = {}
    for metric, fact_names in SEC_FACTS.items():
        rows = _annual_facts(companyfacts, fact_names)
        if not rows:
            output[metric] = None
            continue
        latest = rows[-1]
        prior = next((row for row in reversed(rows[:-1]) if row["period_end"] < latest["period_end"]), None)
        change_pct = None
        if prior and prior["value"] != 0:
            change_pct = (latest["value"] / prior["value"] - 1) * 100
        output[metric] = {
            "value_usd": latest["value"],
            "period_end": latest["period_end"],
            "filed": latest["filed"],
            "change_yoy_pct": change_pct,
            "tag": latest["tag"],
        }
    return output


def _latest_filings(submissions: dict[str, Any], cik: str, limit: int = 4) -> list[dict[str, str]]:
    recent = ((submissions.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accession_numbers = recent.get("accessionNumber") or []
    documents = recent.get("primaryDocument") or []
    rows = []
    for index, form in enumerate(forms):
        if form not in SEC_FORMS or index >= len(dates):
            continue
        accession = accession_numbers[index] if index < len(accession_numbers) else ""
        document = documents[index] if index < len(documents) else ""
        accession_path = str(accession).replace("-", "")
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession_path}/{document}" if accession_path and document else ""
        rows.append({
            "form": str(form),
            "filing_date": str(dates[index]),
            "report_date": str(report_dates[index]) if index < len(report_dates) else "",
            "url": url,
        })
        if len(rows) >= limit:
            break
    return rows


def fetch_sec_company_data(
    user_agent: str,
    *,
    session: Any = None,
    delay_seconds: float = 0.12,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 20,
) -> dict[str, Any]:
    """Fetch current filings and latest annual US-GAAP facts from SEC EDGAR."""
    user_agent = validate_sec_user_agent(user_agent)
    session = session or requests.Session()
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    companies: list[dict[str, Any]] = []
    errors: list[str] = []
    request_count = 0

    def get_json(url: str) -> dict[str, Any]:
        nonlocal request_count
        if request_count and delay_seconds > 0:
            sleep(delay_seconds)
        response = session.get(url, headers=headers, timeout=timeout)
        request_count += 1
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("SEC retornou JSON fora do formato esperado.")
        return payload

    for company in SEC_COMPANIES:
        try:
            submissions = get_json(SEC_SUBMISSIONS_URL.format(cik=company["cik"]))
            facts = get_json(SEC_COMPANYFACTS_URL.format(cik=company["cik"]))
            companies.append({
                **company,
                "filings": _latest_filings(submissions, company["cik"]),
                "annual_facts": _metric_snapshot(facts),
            })
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{company['symbol']}: {type(exc).__name__}")

    if not companies:
        raise RuntimeError("SEC não retornou dados para a cesta acompanhada. " + ", ".join(errors))
    return {
        "source": "SEC EDGAR · Submissions + CompanyFacts",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "status": "partial" if errors else "available",
        "companies": companies,
        "errors": errors,
    }
