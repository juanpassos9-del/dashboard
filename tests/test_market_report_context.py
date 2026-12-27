from datetime import datetime, timezone

from execution.market_report_context import build_operational_context, render_local_report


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
    assert sections["world_indices"]["reading"] == "Predomínio positivo nas cotações frescas."
    assert sections["us_equities"]["fresh_count"] == 0
    assert sections["us_equities"]["last_close_count"] == 1
    assert sections["us_equities"]["stale_count"] == 1
    assert sections["us_equities"]["reading"].startswith("Sem cotações")
    assert sections["brazil_em"]["fresh_count"] == 2
    assert sections["crypto"]["selected"][0]["symbol"] == "BTC-USD"
    assert sections["commodities"]["selected"][0]["symbol"] == "BZ=F"


def test_local_report_marks_stale_quotes_as_reference_not_current_signal():
    context = build_operational_context({}, _snapshot(), [], now=NOW)
    report = render_local_report(context, "Tarde", "2026-12-27", [], [], "fixture")

    assert "### Panorama operacional" in report
    assert "### Leitura por mercado" in report
    assert "Sem cotações dentro do limite de frescor" in report
    assert "ATRASADO/REFERÊNCIA" in report
    assert "ÚLTIMO FECHAMENTO" in report
    assert "viés dela fica suspenso" in report
