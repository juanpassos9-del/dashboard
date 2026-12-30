"""Plain-language interpretation helpers for the Terminal B3 quant models."""

from __future__ import annotations

import math
from typing import Any


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def build_dre_intelligence(rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Rank only scored, sufficiently covered DRE observations."""
    eligible = [
        row for row in rows or []
        if _number(row.get("score")) is not None and (_number(row.get("factor_coverage")) or 0) >= 3
    ]
    eligible.sort(key=lambda row: (_number(row.get("score")) or 0.0, str(row.get("symbol") or "")), reverse=True)
    return {
        "leaders": eligible[:3],
        "scored": len(eligible),
        "universe": len(rows or []),
        "basis": "Score DRE: qualidade, crescimento e trajetória; comparação setorial quando há pares suficientes.",
    }


def build_graham_intelligence(rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Rank Graham discounts/premiums separately from the peer-relative score."""
    rows = rows or []
    scored = [row for row in rows if _number(row.get("valuation_score")) is not None]
    scored.sort(key=lambda row: (_number(row.get("valuation_score")) or 0.0, str(row.get("symbol") or "")), reverse=True)
    comparable = [
        row for row in rows
        if _number(row.get("graham_discount_pct")) is not None
    ]
    cheaper = [row for row in comparable if _number(row.get("graham_discount_pct")) > 0]
    cheaper.sort(key=lambda row: (_number(row.get("graham_discount_pct")) or 0.0, str(row.get("symbol") or "")), reverse=True)
    more_expensive = [row for row in comparable if _number(row.get("graham_discount_pct")) < 0]
    more_expensive.sort(key=lambda row: (_number(row.get("graham_discount_pct")) or 0.0, str(row.get("symbol") or "")))
    return {
        "leaders": scored[:3],
        "scored": len(scored),
        "universe": len(rows),
        "cheaper": cheaper[:3],
        "more_expensive": more_expensive[:3],
        "formula_coverage": len(comparable),
        "cheaper_count": len(cheaper),
        "more_expensive_count": len(more_expensive),
    }


def build_fii_intelligence(data: dict[str, Any] | None) -> dict[str, Any]:
    """Describe breadth and relative strength in the covered IFIX constituents."""
    data = data or {}
    rows = [row for row in data.get("rows", []) if isinstance(row, dict)]
    weekly = [row for row in rows if _number(row.get("return_5d")) is not None]
    relative = [row for row in rows if _number(row.get("relative_5d")) is not None]
    breadth = _number((data.get("breadth") or {}).get("5d"))
    median_weekly = _number((data.get("median_return") or {}).get("5d"))
    ifix_weekly = _number((data.get("benchmark") or {}).get("return_5d"))
    median_relative = _number((data.get("weekly_relative") or {}).get("median_pp"))

    if len(weekly) < 3:
        headline = "Cobertura insuficiente para uma leitura ampla dos FIIs"
        detail = f"Há {len(weekly)} fundos com retorno semanal calculável; a amostra não sustenta uma classificação de amplitude."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly > 0:
        headline = "Avanço semanal disseminado, com IFIX positivo"
        detail = f"{breadth:.0f}% dos FIIs cobertos subiram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly < 0:
        headline = "Pressão semanal disseminada, com IFIX negativo"
        detail = f"{100 - breadth:.0f}% dos FIIs cobertos caíram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly <= 0:
        headline = "Amplitude positiva sem confirmação do IFIX"
        detail = f"A maioria dos fundos cobertos avançou ({breadth:.0f}%), mas o IFIX não acompanhou ({ifix_weekly:+.2f}%), sugerindo desempenho desigual entre componentes."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly >= 0:
        headline = "IFIX resiliente apesar da maioria em queda"
        detail = f"Só {breadth:.0f}% dos fundos cobertos subiram, enquanto o IFIX marcou {ifix_weekly:+.2f}%; o índice e a amplitude estão divergentes."
    else:
        headline = "Rotação e dispersão entre os FIIs"
        detail = f"A amplitude semanal foi de {breadth:.0f}% e o retorno mediano de {median_weekly:+.2f}%; a direção não foi uniforme na cesta coberta."

    best_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0, reverse=True)[:3]
    weakest_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0)[:3]
    return {
        "headline": headline,
        "detail": detail,
        "coverage": len(rows),
        "weekly_coverage": len(weekly),
        "median_relative_pp": median_relative,
        "relative_leaders": best_relative,
        "relative_laggards": weakest_relative,
        "basis": "Retornos de fechamento ajustado e comparação com IFIX; descrição estatística da amostra, não recomendação.",
    }


def interpret_dcf_scenario(
    scenario: dict[str, Any] | None,
    *,
    market_price: Any,
    market_date: str | None,
    cost_of_equity_pct: Any,
    terminal_growth_pct: Any,
) -> dict[str, Any]:
    """Explain a single-asset DCF scenario without turning it into a trade signal."""
    scenario = scenario or {}
    price = _number(market_price)
    value_per_share = _number(scenario.get("value_per_share"))
    terminal_share = _number(scenario.get("terminal_share_pct"))
    ke = _number(cost_of_equity_pct)
    terminal_growth = _number(terminal_growth_pct)

    if value_per_share is None or price is None or price <= 0:
        headline = "Comparação por ação indisponível"
        detail = "O cenário não tem, ao mesmo tempo, valor por ação calculado e cotação válida para comparação."
        gap = None
    else:
        gap = (value_per_share / price - 1) * 100
        if gap > 5:
            headline = "Valor do cenário acima da última cotação"
            detail = f"O valor estimado pelo DCF fica {gap:.1f}% acima do preço de referência."
        elif gap < -5:
            headline = "Valor do cenário abaixo da última cotação"
            detail = f"O valor estimado pelo DCF fica {abs(gap):.1f}% abaixo do preço de referência."
        else:
            headline = "Valor do cenário próximo da última cotação"
            detail = f"A diferença entre o valor estimado e o preço de referência é {gap:+.1f}%, dentro da faixa de ±5%."

    if terminal_share is None:
        terminal_note = "Peso do valor terminal não disponível."
    elif terminal_share >= 80:
        terminal_note = f"Alta dependência do valor terminal ({terminal_share:.1f}% do equity); pequenas mudanças nas premissas podem alterar bastante o resultado."
    elif terminal_share >= 60:
        terminal_note = f"Dependência relevante do valor terminal ({terminal_share:.1f}% do equity); confira a tabela de sensibilidade."
    else:
        terminal_note = f"O valor terminal representa {terminal_share:.1f}% do equity; ainda assim, valide a sensibilidade das premissas."

    spread = ke - terminal_growth if ke is not None and terminal_growth is not None else None
    spread_note = (
        f"Ke − crescimento terminal = {spread:.2f} p.p."
        if spread is not None
        else "Ke ou crescimento terminal não informado."
    )
    return {
        "headline": headline,
        "detail": detail,
        "gap_pct": gap,
        "market_date": market_date or "data não informada",
        "terminal_note": terminal_note,
        "spread_note": spread_note,
        "is_comparable": gap is not None,
    }
