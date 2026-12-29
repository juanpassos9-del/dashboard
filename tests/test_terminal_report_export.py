from io import BytesIO

from openpyxl import load_workbook

from execution.terminal_report_export import (
    build_excel_workbook,
    build_terminal_b3_export_sheets,
    build_terminal_us_export_sheets,
)


def test_b3_export_includes_all_loaded_quants_and_nested_history():
    sheets = build_terminal_b3_export_sheets(
        report={"rows": [{"symbol": "PETR4", "price": 35.5}], "sectors": [{"sector": "Energia", "weekly": 1.2}]},
        dre_screen={"rows": [{"symbol": "PETR4", "annual_history": [{"period_end": "2025-12-31", "net_income": 10}]}]},
        graham={"rows": [{"symbol": "PETR4", "graham_price": 40}]},
        dcf={"rows": [{"symbol": "PETR4", "history": [{"year": 2025, "fcf_proxy": 12}], "balance_history": [{"year": 2025, "equity": 80}]}]},
        quality={"rows": [{"symbol": "PETR4", "quality_score": 77, "drivers": ["FCF"]}]},
        dcf_current={"symbol": "PETR4", "scenario": {"equity_value": 100, "projections": [{"year": 2026, "fcf": 15}]}, "sensitivity": [{"Ke": 12, "value": 42}]},
    )

    workbook = load_workbook(BytesIO(build_excel_workbook(sheets)), data_only=True)
    assert {"Cotacoes", "Screening DRE", "DRE Historico", "Graham", "CVM Fluxo", "CVM Balanco", "Quant Qualidade", "DCF Cenario", "DCF Projecoes", "DCF Sensibilidade"}.issubset(workbook.sheetnames)
    assert workbook["CVM Fluxo"]["C2"].value == 2025
    assert workbook["Quant Qualidade"]["C2"].value == "[\"FCF\"]"


def test_us_export_marks_unloaded_sources_and_includes_sec_history():
    sheets = build_terminal_us_export_sheets(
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

    workbook = load_workbook(BytesIO(build_excel_workbook(sheets)), data_only=True)
    assert "SEC Historico" in workbook.sheetnames
    assert workbook["SEC Historico"]["C2"].value == "revenue"
    coverage_rows = list(workbook["Cobertura"].values)
    assert any(row[0] == "Graham" and row[1] == "Não carregado / sem observações" for row in coverage_rows[1:])
