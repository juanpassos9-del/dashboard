from datetime import date, timedelta

from execution.institutional_positioning import (
    CFTC_MARKETS,
    TFF_DATASET,
    _market_payload,
    build_cot_dashboard,
)


def _tff_row(report_day: date, net: float) -> dict:
    return {
        "market_and_exchange_names": "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE",
        "report_date_as_yyyy_mm_dd": report_day.isoformat(),
        "cftc_contract_market_code": "13874A",
        "commodity_name": "E-MINI S&P 500",
        "open_interest_all": "1000",
        "contract_units": "50",
        "futonly_or_combined": "Combined",
        "dealer_positions_long_all": "500",
        "dealer_positions_short_all": "400",
        "dealer_positions_spread_all": "40",
        "asset_mgr_positions_long": str(max(net, 0)),
        "asset_mgr_positions_short": str(max(-net, 0)),
        "asset_mgr_positions_spread": "0",
        "lev_money_positions_long": "250",
        "lev_money_positions_short": "300",
        "lev_money_positions_spread": "20",
        "other_rept_positions_long": "100",
        "other_rept_positions_short": "90",
        "other_rept_positions_spread": "0",
        "nonrept_positions_long_all": "50",
        "nonrept_positions_short_all": "70",
    }


def test_market_payload_calculates_net_change_and_historical_extreme():
    today = date(2026, 5, 29)
    rows = [_tff_row(today - timedelta(days=7 * (53 - index)), -100 + index) for index in range(53)]
    rows.append(_tff_row(today, 800))
    market_spec = next(market for market in CFTC_MARKETS if market.asset == "S&P 500")

    result = _market_payload(market_spec, rows)
    asset_managers = next(category for category in result["categories"] if category["name"] == "Asset managers")

    assert result["covered"] is True
    assert result["report_date"] == today.isoformat()
    assert asset_managers["net_pct_oi"] == 80.0
    assert asset_managers["change_pp"] > 80.0
    assert asset_managers["percentile"] >= 90.0
    assert asset_managers["change_long"] == 800.0
    assert asset_managers["change_short"] == -48.0
    assert "Posição no extremo superior histórico" in asset_managers["alerts"]
    assert "aumentaram posições compradas" in asset_managers["flow_interpretation"]
    assert "reduziram posições vendidas" in asset_managers["flow_interpretation"]
    assert "Divergência de exposição" in result["group_reading"]


def test_market_payload_marks_missing_contract_as_uncovered():
    market_spec = next(market for market in CFTC_MARKETS if market.asset == "Nasdaq 100")

    result = _market_payload(market_spec, [])

    assert result["covered"] is False
    assert result["categories"] == []
    assert result["history"] == []


def test_dashboard_keeps_mapping_and_coverage_explicit():
    market_spec = next(market for market in CFTC_MARKETS if market.asset == "S&P 500")
    raw = {
        "rows_by_dataset": {TFF_DATASET: [_tff_row(date(2026, 5, 29), 100)]},
        "captured_at": "2026-05-29T12:00:00+00:00",
        "errors": {},
    }

    result = build_cot_dashboard(raw)

    assert result["mapped_count"] == len(CFTC_MARKETS)
    assert result["covered_count"] == 1
    assert result["latest_report_date"] == "2026-05-29"
    assert "contagem não ponderada" in result["overall_interpretation"]
    assert result["class_summaries"][0]["covered_assets"] == 1
    assert any(market["asset"] == market_spec.asset and market["covered"] for market in result["markets"])
