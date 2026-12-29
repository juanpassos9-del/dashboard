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
SEC_TERMINAL_US_COMPANIES: tuple[dict[str, str], ...] = (
    *SEC_COMPANIES,
    {"symbol": "AVGO", "name": "Broadcom", "cik": "0001730168"},
    {"symbol": "JPM", "name": "JPMorgan Chase", "cik": "0000019617"},
    {"symbol": "BAC", "name": "Bank of America", "cik": "0000070858"},
    {"symbol": "GS", "name": "Goldman Sachs", "cik": "0000886982"},
    {"symbol": "XOM", "name": "Exxon Mobil", "cik": "0000034088"},
    {"symbol": "CVX", "name": "Chevron", "cik": "0000093410"},
    {"symbol": "LLY", "name": "Eli Lilly", "cik": "0000059478"},
    {"symbol": "JNJ", "name": "Johnson & Johnson", "cik": "0000200406"},
    {"symbol": "UNH", "name": "UnitedHealth Group", "cik": "0000731766"},
    {"symbol": "WMT", "name": "Walmart", "cik": "0000104169"},
    {"symbol": "COST", "name": "Costco", "cik": "0000909832"},
    {"symbol": "HD", "name": "Home Depot", "cik": "0000354950"},
    {"symbol": "CAT", "name": "Caterpillar", "cik": "0000018230"},
    {"symbol": "GE", "name": "GE Aerospace", "cik": "0000040545"},
    {"symbol": "AMD", "name": "AMD", "cik": "0000002488"},
    {"symbol": "ORCL", "name": "Oracle", "cik": "0001341439"},
    {"symbol": "CRM", "name": "Salesforce", "cik": "0001108524"},
    {"symbol": "NFLX", "name": "Netflix", "cik": "0001065280"},
    {"symbol": "KO", "name": "Coca-Cola", "cik": "0000021344"},
    {"symbol": "PG", "name": "Procter & Gamble", "cik": "0000080428"},
    {"symbol": "PFE", "name": "Pfizer", "cik": "0000078003"},
    {"symbol": "IBM", "name": "IBM", "cik": "0000051143"},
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
    "eps": ("EarningsPerShareDiluted", "EarningsPerShareBasic"),
    "equity": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    "shares": ("WeightedAverageNumberOfDilutedSharesOutstanding", "EntityCommonStockSharesOutstanding"),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
    "current_debt": ("LongTermDebtCurrent", "LongTermDebtAndFinanceLeaseObligationsCurrent"),
    "long_term_debt": ("LongTermDebtNoncurrent", "LongTermDebtAndFinanceLeaseObligationsNoncurrent"),
}
SEC_FACT_UNITS = {"eps": ("USD / shares", "USD/shares"), "shares": ("shares",)}
SEC_INSTANT_FACTS = {
    "Assets", "StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    "EntityCommonStockSharesOutstanding", "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "LongTermDebtCurrent",
    "LongTermDebtAndFinanceLeaseObligationsCurrent", "LongTermDebtNoncurrent",
    "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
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


def _annual_facts(
    companyfacts: dict[str, Any],
    fact_names: tuple[str, ...],
    *,
    units_to_try: tuple[str, ...] = ("USD",),
) -> list[dict[str, Any]]:
    taxonomy = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    for fact_name in fact_names:
        fact = taxonomy.get(fact_name)
        if not isinstance(fact, dict):
            continue
        units = fact.get("units") or {}
        selected_unit = next((unit for unit in units_to_try if units.get(unit)), None)
        entries = units.get(selected_unit) if selected_unit else []
        rows = []
        for entry in entries:
            if entry.get("form") not in {"10-K", "10-K/A", "10-KT"} or entry.get("fp") != "FY":
                continue
            value = _finite_number(entry.get("val"))
            if value is None or not entry.get("end"):
                continue
            start = entry.get("start")
            if fact_name not in SEC_INSTANT_FACTS and not start:
                continue
            rows.append({
                "period_end": str(entry["end"]),
                "filed": str(entry.get("filed") or ""),
                "fy": _finite_number(entry.get("fy")),
                "value": value,
                "unit": selected_unit,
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
        rows = _annual_facts(companyfacts, fact_names, units_to_try=SEC_FACT_UNITS.get(metric, ("USD",)))
        if not rows:
            output[metric] = None
            continue
        latest = rows[-1]
        prior = next((row for row in reversed(rows[:-1]) if row["period_end"] < latest["period_end"]), None)
        change_pct = None
        if prior and prior["value"] != 0:
            change_pct = (latest["value"] / prior["value"] - 1) * 100
        output[metric] = {
            "value": latest["value"],
            "value_usd": latest["value"] if latest.get("unit") == "USD" else None,
            "unit": latest.get("unit"),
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
    company_universe: tuple[dict[str, str], ...] | list[dict[str, str]] | None = None,
    include_filings: bool = True,
) -> dict[str, Any]:
    """Fetch current filings and latest annual US-GAAP facts from SEC EDGAR."""
    user_agent = validate_sec_user_agent(user_agent)
    session = session or requests.Session()
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    company_results: list[dict[str, Any]] = []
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

    for company in company_universe if company_universe is not None else SEC_COMPANIES:
        try:
            submissions = get_json(SEC_SUBMISSIONS_URL.format(cik=company["cik"])) if include_filings else {}
            facts = get_json(SEC_COMPANYFACTS_URL.format(cik=company["cik"]))
            company_results.append({
                **company,
                "filings": _latest_filings(submissions, company["cik"]) if include_filings else [],
                "annual_facts": _metric_snapshot(facts),
                "annual_history": {
                    metric: _annual_facts(facts, fact_names, units_to_try=SEC_FACT_UNITS.get(metric, ("USD",)))
                    for metric, fact_names in SEC_FACTS.items()
                },
            })
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{company['symbol']}: {type(exc).__name__}")

    if not company_results:
        raise RuntimeError("SEC não retornou dados para a cesta acompanhada. " + ", ".join(errors))
    return {
        "source": "SEC EDGAR · Submissions + CompanyFacts" if include_filings else "SEC EDGAR · CompanyFacts",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "status": "partial" if errors else "available",
        "companies": company_results,
        "errors": errors,
    }
