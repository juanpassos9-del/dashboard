import pytest

from execution.terminal_b3_market_intelligence import (
    build_dre_intelligence,
    build_graham_intelligence,
    interpret_dcf_scenario,
)


def test_dre_intelligence_ranks_only_scored_rows_with_minimum_coverage():
    result = build_dre_intelligence([
        {"symbol": "AAA3", "score": 72, "factor_coverage": 4},
        {"symbol": "BBB3", "score": 91, "factor_coverage": 2},
        {"symbol": "CCC3", "score": 84, "factor_coverage": 5},
        {"symbol": "DDD3", "score": None, "factor_coverage": 5},
    ])

    assert [row["symbol"] for row in result["leaders"]] == ["CCC3", "AAA3"]
    assert result["scored"] == 2
    assert result["universe"] == 4


def test_graham_intelligence_distinguishes_relative_leader_from_largest_discount():
    result = build_graham_intelligence([
        {"symbol": "AAA3", "valuation_score": 90, "graham_discount_pct": 8},
        {"symbol": "BBB3", "valuation_score": 80, "graham_discount_pct": 25},
        {"symbol": "CCC3", "valuation_score": None, "graham_discount_pct": -4},
    ])

    assert result["leaders"][0]["symbol"] == "AAA3"
    assert result["largest_discount"]["symbol"] == "BBB3"
    assert result["discounted_count"] == 2


def test_dcf_interpretation_is_conditional_and_flags_terminal_dependency():
    result = interpret_dcf_scenario(
        {"value_per_share": 120, "terminal_share_pct": 84},
        market_price=100,
        market_date="2026-12-27",
        cost_of_equity_pct=15,
        terminal_growth_pct=3,
    )

    assert result["headline"] == "Valor do cenário acima da última cotação"
    assert result["gap_pct"] == pytest.approx(20)
    assert "Alta dependência" in result["terminal_note"]
    assert result["spread_note"] == "Ke − crescimento terminal = 12.00 p.p."
    assert result["is_comparable"] is True


def test_dcf_interpretation_does_not_invent_per_share_comparison():
    result = interpret_dcf_scenario(
        {"equity_value": 1_000_000, "value_per_share": None},
        market_price=20,
        market_date=None,
        cost_of_equity_pct=15,
        terminal_growth_pct=3,
    )

    assert result["headline"] == "Comparação por ação indisponível"
    assert result["gap_pct"] is None
    assert result["is_comparable"] is False
