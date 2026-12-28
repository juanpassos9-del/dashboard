from datetime import datetime, timezone
import json

from execution.market_report_context import build_operational_context, build_visual_snapshot, render_local_report
from execution.market_report_context import format_context, format_quote
from execution.market_report_sources import (
    assess_page_snapshots,
    cryptodash_snapshot,
    merge_page_snapshot,
    renda_fixa_br_snapshot,
    summary_page_snapshot,
    terminal_global_snapshot,
    watchlist_quant_snapshot,
)


NOW = datetime(2026, 12, 27, 17, 0, tzinfo=timezone.utc)


def _quote(symbol, name, price, change, timestamp, quote_class="equity"):
    return {
        "symbol": symbol,
        "name": name,
        "price": price,
        "change": change,
        "quote_class": quote_class,
        "source": "fixture",
        "source_timestamp": timestamp,
    }


def _snapshot():
    fresh_time = "2026-12-27T16:59:00+00:00"
    stale_time = "2026-12-20T16:00:00+00:00"
    treasury = _quote("US02Y", "Treasury 2Y", 4.3, 0.15, fresh_time, "treasury")
    treasury["change_bps"] = 3.2
    return {
        "metadata": {"generated_at_utc": fresh_time},
        "categories": {
            "ÍNDICES": [
                _quote("^GSPC", "S&P 500", 7000, 0.8, fresh_time),
                _quote("^IXIC", "Nasdaq", 20000, 0.5, fresh_time),
                _quote("^BVSP", "IBOV", 160000, 0.4, fresh_time),
            ],
            "🇺🇸 ETFs SETORIAIS": [
                _quote("XLK", "Technology", 200, -0.6, stale_time),
                _quote("XLP", "Staples", 80, 0.2, "2026-12-25T20:00:00+00:00"),
            ],
            "🇺🇸 TREASURIES": [treasury],
            "🇧🇷 DI FUTURO": [_quote("DI1F27", "DI Jan 2027", 13.2, -0.1, stale_time, "di")],
            "💱 MOEDAS / FOREX": [_quote("DX-Y.NYB", "DXY", 100, 0.2, fresh_time, "fx")],
            "🌪️ VOLATILIDADE": [_quote("^VIX", "VIX", 18, -2.0, fresh_time, "other")],
            "🌏 EMERGENTES & BRASIL": [_quote("EWZ", "Brazil ETF", 30, 0.3, fresh_time)],
            "🛢️ COMMODITIES & CRIPTO": [
                _quote("BZ=F", "Brent Oil", 80, 0.4, fresh_time, "commodity"),
                _quote("BTC-USD", "Bitcoin", 90000, 1.2, fresh_time, "crypto"),
            ],
        },
    }


def test_market_sections_separate_fresh_quotes_from_stale_references():
    context = build_operational_context({}, _snapshot(), [], now=NOW)
    sections = {section["key"]: section for section in context["sections"]}

    assert sections["world_indices"]["fresh_count"] == 2
    assert sections["world_indices"]["reading"] == "Predomínio positivo entre os ativos observados."
    assert sections["us_equities"]["fresh_count"] == 0
    assert sections["us_equities"]["last_close_count"] == 1
    assert sections["us_equities"]["stale_count"] == 1
    assert sections["us_equities"]["reading"].startswith("Sem observações atuais")
    assert sections["brazil_em"]["fresh_count"] == 2
    assert sections["crypto"]["selected"][0]["symbol"] == "BTC-USD"
    assert sections["commodities"]["selected"][0]["symbol"] == "BZ=F"


def test_local_report_marks_stale_quotes_as_reference_not_current_signal():
    context = build_operational_context({}, _snapshot(), [], now=NOW)
    report = render_local_report(context, "Tarde", "2026-12-27", [], [], "fixture")

    assert "### Panorama operacional" in report
    assert "### Leitura por mercado" in report
    assert "Sem observações atuais suficientes para confirmação intradiária" in report
    assert "referência anterior" in report
    assert "último fechamento" in report
    assert "sem viés intradiário" in report


def test_coverage_is_separated_and_fallback_builds_a_market_narrative():
    context = build_operational_context({}, _snapshot(), [], now=NOW)
    report = render_local_report(context, "Tarde", "2026-12-27", [], [], "fixture")
    formatted = format_context(context)

    assert context["quote_fresh_count"] > 0
    assert context["quote_total_count"] >= context["quote_fresh_count"]
    assert context["page_total_count"] == len(context["page_intelligence"])
    assert "motor macro" in formatted
    assert "ativos com variação comparável" in formatted
    assert "motores utilizáveis" in formatted
    assert "A leitura começa pelos juros americanos" in report
    assert "O dólar/FX é o próximo filtro" in report
    assert "co-movimento, por si só, não prova causalidade" in report
    assert "sem captura persistida" not in report


def test_reader_quote_name_hides_exchange_code_and_quote_provider():
    quote = {
        "symbol": "^KS11",
        "name": "KOSPI (^KS11)",
        "price": 2840.5,
        "change": 0.7,
        "quote_class": "equity",
        "source": "BingX",
    }

    rendered = format_quote(quote)

    assert "índice KOSPI" in rendered
    assert "^KS11" not in rendered
    assert "BingX" not in rendered


def test_page_intelligence_is_attached_to_matching_asset_class():
    source = {
        "schema_version": "page_intelligence_v1",
        "pages": {
            "crypto_terminal": {
                "page_id": "crypto_terminal",
                "page_label": "Crypto Terminal",
                "asset_classes": ["crypto"],
                "summary": "Regime cripto capturado.",
                "signals": ["BTC acima do Realized Price."],
                "status": "available",
                "source_updated_at": "2026-12-27T16:59:00+00:00",
                "captured_at": "2026-12-27T16:59:00+00:00",
                "freshness_limit_seconds": 900,
            }
        },
    }
    context = build_operational_context({}, _snapshot(), [], now=NOW, page_intelligence=source)
    sections = {section["key"]: section for section in context["sections"]}

    crypto_source = next(item for item in sections["crypto"]["page_intelligence"] if item["page_id"] == "crypto_terminal")
    assert crypto_source["status"] == "available"
    assert crypto_source["signals_usable"] is True
    assert crypto_source["signals"] == ["BTC acima do Realized Price."]
    assert any(item["status"] == "not_captured" for item in sections["crypto"]["page_intelligence"])


def test_summary_page_is_collected_once_and_used_in_the_market_report():
    summary = summary_page_snapshot(
        {"BTC": {"pct": 1.4}, "SPX": {"pct": 0.6}, "US10Y": {"delta": 0.02}},
        [
            ("RISCO GLOBAL", "Ações firmes", "S&P +0,6% · cobertura 1/2", "ALTA"),
            ("CRIPTO", "Bitcoin avança", "Aguardando ticks frescos da Hyperliquid", "ALTA"),
        ],
        [
            {"key": "BTC", "label": "Bitcoin", "class": "Cripto", "movement": 1.4, "unit": "%", "score": 1.5},
            {"key": "SPX", "label": "S&P 500", "class": "Índices", "movement": 0.6, "unit": "%", "score": 1.2},
        ],
        [{
            "date": "2026-12-27", "event": "Inflação EUA", "currency": "USD",
            "pre": {"forecast": "2,8%", "operational_summary": "yields podem recuar"},
            "post": {"actual": "2,6%", "forecast": "2,8%", "surprise_label": "abaixo do consenso", "operational_summary": "DXY cedeu"},
        }],
        now=NOW,
    )
    source = {"pages": {"summary": summary}}
    context = build_operational_context({}, _snapshot(), [], now=NOW, page_intelligence=source)
    formatted = format_context(context)
    report = render_local_report(context, "Tarde", "2026-12-27", [], [], "fixture")

    assert summary["page_id"] == "summary"
    assert summary["status"] == "available"
    assert "cobertura 1/2" not in " ".join(summary["signals"])
    assert "frescos" not in " ".join(summary["signals"]).casefold()
    assert "Inflação EUA" in summary["calendar_scenarios"][0]
    assert "2,6% vs. consenso 2,8%" in summary["calendar_scenarios"][0]
    assert "LEITURA CONSOLIDADA DA PÁGINA RESUMO" in formatted
    assert formatted.count("LEITURA CONSOLIDADA DA PÁGINA RESUMO") == 1
    assert "Cenário do calendário" in formatted
    assert "Leitura integrada da página Resumo" in report
    assert "Cenário pré e pós-evento" in report
    assert "Bitcoin avança" in report


def test_visual_snapshot_keeps_only_the_report_quote_and_calendar_fields():
    context = build_operational_context({}, _snapshot(), [], now=NOW)
    context["sections"][0]["selected"][0]["source_timestamp"] = datetime(2026, 12, 27, 16, 59, tzinfo=timezone.utc)
    snapshot = build_visual_snapshot(context, [{
        "date": "2026-12-27", "time": "15:00", "currency": "USD", "event": "Inventories",
        "impact": "HIGH", "actual": "+1.2", "forecast": "-0.9", "previous": "-3.0",
        "unexpected_provider_payload": "must not be copied",
    }])
    indices = next(section for section in snapshot["sections"] if section["key"] == "world_indices")

    assert snapshot["version"] == 1
    assert indices["selected"][0]["symbol"] == "^GSPC"
    assert "unexpected_provider_payload" not in snapshot["calendar_events"][0]
    assert snapshot["calendar_events"][0]["actual"] == "+1.2"
    assert '"source_timestamp": "2026-12-27T16:59:00+00:00"' in json.dumps(snapshot)


def test_stale_and_unknown_page_signals_are_suppressed():
    source = {"pages": {
        "crypto_terminal": {
            "page_id": "crypto_terminal", "page_label": "Crypto Terminal", "asset_classes": ["crypto"],
            "summary": "Captura anterior.", "signals": ["Sinal antigo."], "status": "available",
            "source_updated_at": "2026-12-20T16:00:00+00:00", "captured_at": "2026-12-20T16:00:00+00:00",
            "freshness_limit_seconds": 900,
        },
        "oil": {
            "page_id": "oil", "page_label": "Petróleo", "asset_classes": ["commodities"],
            "summary": "Sem horário.", "signals": ["Sinal sem timestamp."], "status": "available",
            "captured_at": "não informado", "freshness_limit_seconds": 900,
        },
    }}
    snapshots = {item["page_id"]: item for item in assess_page_snapshots(source, now=NOW)}

    assert snapshots["crypto_terminal"]["status"] == "stale"
    assert snapshots["crypto_terminal"]["signals_usable"] is False
    assert snapshots["oil"]["status"] == "unknown_time"
    assert snapshots["oil"]["signals_usable"] is False

    context = build_operational_context({}, _snapshot(), [], now=NOW, page_intelligence=source)
    report = render_local_report(context, "Tarde", "2026-12-27", [], [], "fixture")
    assert "Sinal antigo." not in report
    assert "Sinal sem timestamp." not in report
    assert "somente referência anterior" in report
    assert "horário da captura desconhecido" in report


def test_page_snapshot_merge_preserves_other_pages_and_skips_same_signature():
    first = {"page_id": "crypto_terminal", "signature": "abc", "summary": "crypto"}
    existing = {"pages": {"crypto_terminal": first, "oil": {"page_id": "oil", "signature": "oil"}}}

    assert merge_page_snapshot(existing, first) is existing
    merged = merge_page_snapshot(existing, {"page_id": "crypto_terminal", "signature": "def", "summary": "new"})
    assert merged["pages"]["oil"] == existing["pages"]["oil"]
    assert merged["pages"]["crypto_terminal"]["signature"] == "def"


def test_cryptodash_groups_quotes_by_asset_class_and_marks_rest_fallback():
    result = cryptodash_snapshot([
        {"asset": "BTC", "asset_class": "Cripto", "display_name": "Bitcoin", "change_pct_24h": 2.1, "source": "WebSocket"},
        {"asset": "ETH", "asset_class": "Cripto", "display_name": "Ethereum", "change_pct_24h": -1.2, "source": "REST"},
        {"asset": "SPX", "asset_class": "Índices", "display_name": "S&P 500", "change_pct_24h": 0.5, "source": "WebSocket"},
    ], now=NOW)

    assert set(result["asset_classes"]) == {"crypto", "world_indices"}
    assert result["metrics"] == {"assets": 3, "websocket_fresh": 2}
    assert any("Bitcoin" in signal and "Ethereum" in signal for signal in result["signals"])
    assert any("fallback REST" in limitation for limitation in result["limitations"])


def test_terminal_global_snapshot_keeps_yield_unit_distinct_from_price_returns():
    result = terminal_global_snapshot(
        {"S&P 500": 0.8, "Treasury 2Y": -0.5, "DXY": 0.2},
        {"S&P 500": {"provider": "Hyperliquid"}},
        {"S&P 500": 3},
        window="00:00 BRT",
        now=NOW,
    )

    assert set(result["asset_classes"]) == {"world_indices", "us_rates", "fx"}
    assert any("Treasury 2Y: -0.50% relativo ao yield" in signal for signal in result["signals"])
    assert any("tick WS 3s" in signal for signal in result["signals"])
    assert "desde a abertura do dia (00:00 BRT)" in result["summary"]


def test_renda_fixa_snapshot_keeps_tesouro_and_di_interpretation_in_rates_class():
    result = renda_fixa_br_snapshot(
        {"source": "Tesouro Transparente", "latest_date": "2026-12-26"},
        {"as_of": "2026-12-26", "summary": "Taxas recuaram e PU avançou.", "di_slope": 0.4,
         "di_curve_read": "ascendente", "di_contracts": 40, "implied_inflation": 4.2,
         "inflation_pairs": 3, "median_rate_change_5d": -0.1, "median_pu_change_5d": 0.3},
        now=NOW,
    )

    assert result["asset_classes"] == ["br_di"]
    assert result["status"] == "available"
    assert any("40 vencimentos" in signal for signal in result["signals"])
    assert any("Inflação implícita aproximada" in signal for signal in result["signals"])


def test_watchlist_unready_quant_is_not_misreported_as_a_signal():
    result = watchlist_quant_snapshot({
        "generated_at": "2026-12-27 16:59:00",
        "assets_loaded": 4,
        "screen_realtime_assets": 2,
        "benchmark_pair_trade": {"ready": False, "reason": "Sem histórico alinhado."},
        "return_anomaly": {"ready": True, "pair": "S&P/Nasdaq", "state": "Spread esticado", "zscore": 2.2, "action_guidance": "Aguardar confirmação."},
    }, now=NOW)

    assert len(result["signals"]) == 1
    assert "Spread esticado" in result["signals"][0]
    assert any("Sem histórico alinhado" in item for item in result["limitations"])
