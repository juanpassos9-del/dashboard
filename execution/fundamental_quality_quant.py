"""Additional peer-relative fundamental quality analytics for equity screens."""

from __future__ import annotations

import math
from typing import Any


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _period_key(record: dict[str, Any]) -> str | None:
    value = record.get("period_end")
    if value:
        return str(value)[:10]
    year = record.get("year")
    return f"{int(year)}-12-31" if year is not None else None


def _percentile(value: float, peers: list[float]) -> float | None:
    valid = sorted(item for item in peers if math.isfinite(item))
    if len(valid) < 3:
        return None
    first = next((index for index, item in enumerate(valid) if item >= value), len(valid) - 1)
    last = next((index for index in range(len(valid) - 1, -1, -1) if valid[index] <= value), first)
    return ((first + last) / 2) / (len(valid) - 1) * 100


def _weighted_score(values: list[tuple[float | None, float]]) -> float | None:
    available = [(value, weight) for value, weight in values if value is not None]
    total = sum(weight for _, weight in available)
    return sum(value * weight for value, weight in available) / total if total else None


def _is_financial_sector(sector: str) -> bool:
    text = sector.casefold()
    return any(term in text for term in ("finance", "banco", "seguro", "insurance", "financial"))


def _merge_history(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for record in records:
        key = _period_key(record)
        if not key:
            continue
        target = merged.setdefault(key, {"period_end": key})
        for metric in (
            "revenue", "net_income", "operating_cash_flow", "capex", "capex_cash_flow",
            "fcf_proxy", "assets", "equity", "cash", "debt", "net_debt",
        ):
            value = _number(record.get(metric))
            if value is not None:
                target[metric] = value
    return [merged[key] for key in sorted(merged)]


def _derive_metrics(history: list[dict[str, Any]], sector: str) -> dict[str, Any]:
    if not history:
        return {"latest_period": None}
    latest = history[-1]
    prior = history[-2] if len(history) >= 2 else {}
    revenue = _number(latest.get("revenue"))
    income = _number(latest.get("net_income"))
    cfo = _number(latest.get("operating_cash_flow"))
    capex = _number(latest.get("capex", latest.get("capex_cash_flow")))
    if capex is None:
        fcf = _number(latest.get("fcf_proxy"))
    else:
        fcf = cfo - abs(capex) if cfo is not None else None
    prior_revenue = _number(prior.get("revenue"))
    prior_income = _number(prior.get("net_income"))
    prior_cfo = _number(prior.get("operating_cash_flow"))
    prior_capex = _number(prior.get("capex", prior.get("capex_cash_flow")))
    prior_fcf = (
        prior_cfo - abs(prior_capex)
        if prior_cfo is not None and prior_capex is not None
        else _number(prior.get("fcf_proxy"))
    )

    def growth(current: float | None, previous: float | None) -> float | None:
        return (current / previous - 1) * 100 if current is not None and previous is not None and previous > 0 else None

    earnings_change = None
    if income is not None and prior_income is not None:
        if income > 0 and prior_income > 0:
            earnings_change = 50 + 50 * max(-1.0, min(1.0, income / prior_income - 1))
        elif income > 0:
            earnings_change = 100.0
        elif prior_income > 0:
            earnings_change = 0.0
        elif prior_income == 0:
            earnings_change = 50.0 if income == 0 else 0.0
        else:
            earnings_change = 50 + 50 * max(-1.0, min(1.0, (abs(prior_income) - abs(income)) / abs(prior_income)))

    avg_assets = None
    assets = _number(latest.get("assets"))
    prior_assets = _number(prior.get("assets"))
    if assets is not None and prior_assets is not None and assets > 0 and prior_assets > 0:
        avg_assets = (assets + prior_assets) / 2
    avg_equity = None
    equity = _number(latest.get("equity"))
    prior_equity = _number(prior.get("equity"))
    if equity is not None and prior_equity is not None and equity > 0 and prior_equity > 0:
        avg_equity = (equity + prior_equity) / 2
    net_debt = _number(latest.get("net_debt"))
    if net_debt is None:
        debt, cash = _number(latest.get("debt")), _number(latest.get("cash"))
        if debt is not None and cash is not None:
            net_debt = debt - cash

    financial = _is_financial_sector(sector)
    metrics = {
        "latest_period": latest.get("period_end"),
        "revenue": revenue,
        "net_income": income,
        "operating_cash_flow": cfo,
        "fcf": fcf,
        "net_margin_pct": income / revenue * 100 if income is not None and revenue is not None and revenue > 0 else None,
        "revenue_growth_pct": growth(revenue, prior_revenue),
        "income_growth_pct": growth(income, prior_income),
        "earnings_change_index": earnings_change,
        "cash_flow_growth_pct": growth(cfo, prior_cfo),
        "fcf_growth_pct": growth(fcf, prior_fcf),
        "cash_conversion_x": cfo / income if cfo is not None and income is not None and income > 0 else None,
        "fcf_margin_pct": fcf / revenue * 100 if fcf is not None and revenue is not None and revenue > 0 else None,
        "accrual_ratio_pct": (income - cfo) / avg_assets * 100 if income is not None and cfo is not None and avg_assets else None,
        "roa_pct": income / avg_assets * 100 if income is not None and avg_assets else None,
        "roe_pct": income / avg_equity * 100 if income is not None and avg_equity else None,
        "net_debt_to_equity_x": net_debt / equity if net_debt is not None and equity is not None and equity > 0 and not financial else None,
        "net_debt_to_fcf_x": net_debt / fcf if net_debt is not None and fcf is not None and fcf > 0 and not financial else None,
        "equity_to_assets_pct": equity / assets * 100 if financial and equity is not None and assets is not None and assets > 0 else None,
        "margin_change_pp": (
            income / revenue * 100 - prior_income / prior_revenue * 100
            if income is not None and revenue is not None and revenue > 0
            and prior_income is not None and prior_revenue is not None and prior_revenue > 0
            else None
        ),
    }
    return metrics


def build_fundamental_quality_screen(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Build cash, profitability, momentum and balance-sheet peer-relative scores.

    A metric percentile is emitted only with at least three valid observations in its
    sector or in the full universe. Missing source fields remain missing.
    """
    rows: list[dict[str, Any]] = []
    for observation in observations:
        asset = observation.get("asset") or observation
        sector = str(asset.get("sector") or "Sem setor")
        history = _merge_history(observation.get("history") or [])
        rows.append({
            "symbol": str(asset.get("symbol") or ""),
            "name": str(asset.get("name") or asset.get("symbol") or ""),
            "sector": sector,
            "source": str(observation.get("source") or "Fonte pública"),
            "history_periods": len(history),
            **_derive_metrics(history, sector),
        })

    metric_rules = {
        "cash_conversion_x": True,
        "fcf_margin_pct": True,
        "accrual_ratio_pct": False,
        "net_margin_pct": True,
        "roa_pct": True,
        "roe_pct": True,
        "revenue_growth_pct": True,
        "income_growth_pct": True,
        "earnings_change_index": True,
        "fcf_growth_pct": True,
        "margin_change_pp": True,
        "net_debt_to_equity_x": False,
        "net_debt_to_fcf_x": False,
        "equity_to_assets_pct": True,
    }
    metric_basis: dict[str, dict[str, str]] = {}
    for metric, higher_is_better in metric_rules.items():
        metric_basis[metric] = {}
        for row in rows:
            value = row.get(metric)
            if value is None:
                row[f"{metric}_percentile"] = None
                continue
            sector_values = [
                peer[metric] for peer in rows
                if peer["sector"] == row["sector"] and peer.get(metric) is not None
            ]
            universe_values = [peer[metric] for peer in rows if peer.get(metric) is not None]
            if len(sector_values) >= 3:
                pool, basis = sector_values, "Setor"
            elif len(universe_values) >= 3:
                pool, basis = universe_values, "Universo"
            else:
                pool, basis = [], "Cobertura insuficiente"
            percentile = _percentile(float(value), [float(item) for item in pool]) if pool else None
            if percentile is not None and not higher_is_better:
                percentile = 100 - percentile
            row[f"{metric}_percentile"] = percentile
            metric_basis[metric][row["symbol"]] = basis

    base_dimensions = {
        "cash_quality_score": (("cash_conversion_x", 0.35), ("fcf_margin_pct", 0.40), ("accrual_ratio_pct", 0.25)),
        "profitability_score": (("net_margin_pct", 0.30), ("roa_pct", 0.35), ("roe_pct", 0.35)),
        "momentum_score": (("revenue_growth_pct", 0.25), ("earnings_change_index", 0.35), ("fcf_growth_pct", 0.25), ("margin_change_pp", 0.15)),
        "balance_score": (("net_debt_to_equity_x", 0.50), ("net_debt_to_fcf_x", 0.50)),
    }
    for row in rows:
        dimensions = dict(base_dimensions)
        if _is_financial_sector(row["sector"]):
            dimensions["balance_score"] = (("equity_to_assets_pct", 1.0),)
        for score_key, metric_weights in dimensions.items():
            row[score_key] = _weighted_score([
                (row.get(f"{metric}_percentile"), weight) for metric, weight in metric_weights
            ])
        dimensions_available = sum(row.get(key) is not None for key in dimensions)
        row["dimensions_available"] = dimensions_available
        row["quality_score"] = _weighted_score([
            (row.get("cash_quality_score"), 0.30),
            (row.get("profitability_score"), 0.25),
            (row.get("momentum_score"), 0.25),
            (row.get("balance_score"), 0.20),
        ]) if dimensions_available >= 2 else None
        bases = {
            metric_basis[metric].get(row["symbol"])
            for metric in metric_rules
            if row.get(f"{metric}_percentile") is not None
        }
        row["comparison_basis"] = "Setor" if bases == {"Setor"} else "Universo/setor" if bases else "Sem pares suficientes"
        if row["quality_score"] is None:
            row["classification"] = "Cobertura insuficiente"
        elif row["quality_score"] >= 75:
            row["classification"] = "Perfil forte na cesta"
        elif row["quality_score"] >= 60:
            row["classification"] = "Acima da mediana"
        elif row["quality_score"] >= 40:
            row["classification"] = "Perfil misto"
        else:
            row["classification"] = "Abaixo da mediana"
        row["drivers"] = [
            label for metric, label in (
                ("cash_conversion_x_percentile", "Conversão de lucro em caixa favorável"),
                ("fcf_margin_pct_percentile", "Margem de fluxo de caixa livre favorável"),
                ("roa_pct_percentile", "Retorno sobre ativos favorável"),
                ("roe_pct_percentile", "Retorno sobre patrimônio favorável"),
                ("revenue_growth_pct_percentile", "Crescimento de receita favorável"),
                ("income_growth_pct_percentile", "Crescimento de lucro favorável"),
                ("earnings_change_index_percentile", "Trajetória do lucro favorável"),
                ("net_debt_to_equity_x_percentile", "Alavancagem relativa favorável"),
            ) if row.get(metric) is not None and row[metric] >= 75
        ]

    rows.sort(key=lambda row: (row.get("quality_score") is not None, row.get("quality_score") or -1), reverse=True)
    return {
        "rows": rows,
        "coverage": {
            "scored": sum(row.get("quality_score") is not None for row in rows),
            "universe": len(rows),
            "cash_quality": sum(row.get("cash_quality_score") is not None for row in rows),
            "profitability": sum(row.get("profitability_score") is not None for row in rows),
            "momentum": sum(row.get("momentum_score") is not None for row in rows),
            "balance": sum(row.get("balance_score") is not None for row in rows),
        },
        "model": "Qualidade fundamentalista relativa · caixa, rentabilidade, momentum e balanço",
        "method": "Percentis por setor com 3+ observações válidas; fallback ao universo com 3+; dimensões não cobertas não recebem score.",
    }
