from execution.terminal_report_export import (
    _column_chunks,
    build_terminal_b3_export_sheets,
    build_terminal_report_pdf,
    build_terminal_us_export_sheets,
)


def test_b3_pdf_contains_loaded_quants_history_and_methodology():
    sections = build_terminal_b3_export_sheets(
        report={
            "rows": [{"symbol": "PETR4", "price": 35.5}],
            "sectors": [{"sector": "Energia", "weekly": 1.2}],
            "fiis": {
                "rows": [{"symbol": "HGLG11", "return_5d": 1.5, "relative_5d": 0.8, "volatility_21d_annualized": 12.0}],
                "benchmark": {"price": 3500, "return_5d": 0.7},
                "coverage": {"available": 1, "universe": 1},
                "breadth": {"5d": 100},
                "weekly_relative": {"outperforming": 1, "median_pp": 0.8},
                "constituent_source": "B3",
                "quote_source": "Yahoo Finance",
            },
        },
        dre_screen={"rows": [{"symbol": "PETR4", "annual_history": [{"period_end": "2025-12-31", "net_income": 10}]}]},
        graham={"rows": [{"symbol": "PETR4", "graham_price": 40, "graham_discount_pct": 11.25}]},
        dcf={"rows": [{"symbol": "PETR4", "history": [{"year": 2025, "fcf_proxy": 12}], "balance_history": [{"year": 2025, "equity": 80}]}]},
        quality={"rows": [{"symbol": "PETR4", "quality_score": 77, "drivers": ["FCF"]}]},
        dcf_current={"symbol": "PETR4", "scenario": {"equity_value": 100, "projections": [{"year": 2026, "fcf": 15}]}, "sensitivity": [{"Ke": 12, "value": 42}]},
    )

    assert {"Cotacoes", "IFIX FIIs", "Quant IFIX", "FIIs Risco Liquidez", "Screening DRE", "DRE Historico", "Graham", "CVM Fluxo", "CVM Balanco", "Quant Qualidade", "DCF Cenario", "DCF Projecoes", "DCF Sensibilidade", "Metodos e premissas"}.issubset(sections)
    assert sections["IFIX FIIs"][0]["symbol"] == "HGLG11"
    pdf = build_terminal_report_pdf(title="Terminal B3 · Relatório completo", sections=sections)
    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert len(pdf) > 3000


def test_us_pdf_marks_unloaded_sources_and_includes_sec_history():
    sections = build_terminal_us_export_sheets(
        report={"rows": [{"symbol": "AAPL", "price": 200}], "sectors": []},
        sec_data={"source": "SEC EDGAR", "companies": [{
            "symbol": "AAPL", "name": "Apple",
            "annual_facts": {"net_income": {"value": 10, "period_end": "2025-12-31"}},
            "annual_history": {"revenue": [{"period_end": "2025-12-31", "value": 100}]},
        }]},
        dre_screen={"rows": [{"symbol": "AAPL", "score": 80}]},
        graham={"rows": []},
        dcf={"rows": [], "assumptions": {"wacc_pct": 9}},
        quality={"rows": [{"symbol": "AAPL", "quality_score": 75}]},
    )

    assert "SEC Historico" in sections
    assert sections["SEC Historico"][0]["metric"] == "revenue"
    assert any(row["Conjunto"] == "Graham" and row["Estado"] == "Não carregado / sem observações" for row in sections["Cobertura"])
    pdf = build_terminal_report_pdf(title="Terminal EUA · Relatório completo", sections=sections)
    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert len(pdf) > 2500


def test_wide_tables_are_split_without_dropping_any_column():
    columns = ["symbol", "name"] + [f"metric_{index}" for index in range(12)]
    chunks = _column_chunks(columns, max_columns=6)

    assert len(chunks) == 3
    assert all("symbol" in chunk and "name" in chunk for chunk in chunks)
    assert {column for chunk in chunks for column in chunk} == set(columns)


def test_pdf_paginates_large_tables():
    rows = [
        {"symbol": f"EQ{index:03d}", "name": f"Empresa {index}", **{f"metric_{field}": index * field for field in range(1, 13)}}
        for index in range(120)
    ]

    pdf = build_terminal_report_pdf(title="Terminal EUA", sections={"Cotacoes": rows})

    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 12000
