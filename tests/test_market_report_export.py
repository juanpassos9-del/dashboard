from execution.market_report_export import (
    build_market_report_markdown,
    build_market_report_pdf,
    market_report_filename,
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
