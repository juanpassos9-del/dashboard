from execution.market_report_export import (
    build_market_report_markdown,
    build_market_report_pdf,
    build_market_report_visual_pdf,
    market_report_public_text,
    market_report_filename,
    market_report_visual_quotes,
)


def test_market_report_exports_selected_snapshot_metadata_and_content():
    report = {
        "date": "2026-12-28",
        "slot": "manha",
        "slot_label": "Manhã",
        "updated_at": "2026-12-28 08:30:00",
        "provider": "Local",
        "macro_regime": "Misto",
        "macro_score": 2.5,
        "confidence": "Média",
        "coverage_pct": 75,
        "quote_fresh_count": 3,
        "quote_total_count": 4,
        "page_usable_count": 2,
        "page_total_count": 3,
        "calendar_source": "Calendário local",
        "report": "### Panorama operacional\nO **mercado** está misto.",
    }

    markdown = build_market_report_markdown(report)
    pdf = build_market_report_pdf(report)

    assert "Manhã" in markdown
    assert "O **mercado** está misto." in markdown
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1000
    assert market_report_filename(report, "pdf") == "market-report-2026-12-28-manha.pdf"


def test_markdown_export_marks_missing_values_without_fabricating_data():
    markdown = build_market_report_markdown({"report": "Sem dados"})

    assert "Regime global:** —" in markdown
    assert "Cobertura macro:** —" in markdown
    assert "Sem dados" in markdown


def test_reader_narrative_replaces_instrument_codes_and_removes_quote_sources():
    report = {
        "report": "KOSPI (^KS11) avançou. A cotação via BingX e WebSocket foi positiva.",
        "visual_snapshot": {
            "version": 1,
            "sections": [{
                "key": "world_indices",
                "selected": [{"symbol": "^KS11", "name": "KOSPI (^KS11)", "quote_class": "equity"}],
            }],
        },
    }

    rendered = market_report_public_text(report)

    assert "índice KOSPI" in rendered
    assert "^KS11" not in rendered
    assert "BingX" not in rendered
    assert "WebSocket" not in rendered


def test_visual_pdf_uses_snapshot_and_charts_only_fresh_observations():
    report = {
        "date": "2026-12-28", "slot": "manha", "slot_label": "Manhã", "updated_at": "08:30",
        "provider": "Local", "macro_regime": "Misto", "confidence": "Média", "coverage_pct": 75,
        "quote_fresh_count": 2, "quote_total_count": 3, "page_usable_count": 2, "page_total_count": 3,
        "report": "### Panorama operacional\nDólar estável e índices em alta.",
        "visual_snapshot": {
            "version": 1,
            "sections": [
                {"key": "world_indices", "label": "Índices", "kind": "indices", "fresh_count": 1, "total": 2,
                 "reading": "Predomínio positivo.", "selected": [
                     {"symbol": "^GSPC", "name": "S&P 500", "price": 7000, "change": 0.6, "quote_class": "equity", "state": "fresh"},
                     {"symbol": "^IXIC", "name": "Nasdaq", "price": 20000, "change": -1.2, "quote_class": "equity", "state": "stale"},
                 ]},
                {"key": "us_rates", "label": "Juros EUA", "kind": "rates", "fresh_count": 1, "total": 1,
                 "reading": "Yields mistos.", "selected": [
                     {"symbol": "US10Y", "name": "Treasury 10Y", "price": 4.2, "change_bps": 3.0, "quote_class": "treasury", "state": "fresh"},
                 ]},
            ],
            "calendar_events": [{"time": "10:00", "currency": "USD", "event": "PMI", "impact": "HIGH", "actual": "52", "forecast": "51", "previous": "50"}],
        },
    }

    quotes = market_report_visual_quotes(report)
    pdf = build_market_report_visual_pdf(report)

    assert [quote["symbol"] for quote in quotes] == ["^GSPC", "US10Y"]
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 3000


def test_visual_pdf_handles_full_snapshot_with_all_asset_classes():
    section_keys = ["world_indices", "us_equities", "us_rates", "fx", "brazil_em", "commodities", "crypto", "volatility", "br_di"]
    sections = []
    for section_index, key in enumerate(section_keys):
        quote_class = "treasury" if key == "us_rates" else "di" if key == "br_di" else "equity"
        selected = [{
            "symbol": f"ASSET{section_index}{index}", "name": f"Ativo {section_index}-{index}",
            "price": 100 + index, "change": (index - 2) * 0.25, "change_bps": (index - 2) * 1.5,
            "quote_class": quote_class, "state": "fresh",
        } for index in range(6)]
        sections.append({"key": key, "label": key, "kind": "rates" if quote_class in {"di", "treasury"} else "equities", "fresh_count": 6, "total": 6, "reading": "Movimento misto no snapshot.", "selected": selected})
    report = {
        "date": "2026-12-28", "slot": "tarde", "slot_label": "Tarde", "updated_at": "16:00",
        "macro_regime": "Misto", "confidence": "Média", "coverage_pct": 80,
        "quote_fresh_count": 54, "quote_total_count": 60, "page_usable_count": 7, "page_total_count": 8,
        "report": "### Panorama operacional\nA leitura integra nove classes de ativos e preserva a qualidade do snapshot.",
        "visual_snapshot": {"version": 1, "sections": sections, "calendar_events": [
            {"time": f"{hour}:00", "currency": "USD", "event": f"Evento {hour}", "impact": "HIGH"} for hour in range(7, 14)
        ]},
    }

    pdf = build_market_report_visual_pdf(report)

    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 5000
