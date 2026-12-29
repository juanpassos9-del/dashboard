"""Build complete, source-aware Excel exports for the equity terminals."""

from __future__ import annotations

import io
import json
import math
from datetime import date, datetime, timezone
from typing import Any


def _records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _without(record: dict[str, Any], *keys: str) -> dict[str, Any]:
    excluded = set(keys)
    return {key: value for key, value in record.items() if key not in excluded}


def _history_records(rows: list[dict[str, Any]], history_key: str) -> list[dict[str, Any]]:
    output = []
    for row in rows:
        for item in _records(row.get(history_key)):
            output.append({
                "symbol": row.get("symbol"),
                "name": row.get("name"),
                **item,
            })
    return output


def _coverage_row(label: str, data: Any, source: str) -> dict[str, Any]:
    rows = _records((data or {}).get("rows")) if isinstance(data, dict) else []
    return {
        "Conjunto": label,
        "Estado": "Disponível" if rows else "Não carregado / sem observações",
        "Registros": len(rows),
        "Fonte": source or (data or {}).get("source", "") if isinstance(data, dict) else source,
    }


def build_terminal_b3_export_sheets(
    *,
    report: dict[str, Any] | None,
    dre_screen: dict[str, Any] | None,
    graham: dict[str, Any] | None,
    dcf: dict[str, Any] | None,
    quality: dict[str, Any] | None,
    dcf_current: dict[str, Any] | None = None,
    profit_price: dict[str, Any] | None = None,
    macro_context: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    report, dre_screen, graham = report or {}, dre_screen or {}, graham or {}
    dcf, quality, dcf_current = dcf or {}, quality or {}, dcf_current or {}
    market_rows = _records(report.get("rows"))
    sector_rows = _records(report.get("sectors"))
    dcf_rows = _records(dcf.get("rows"))
    sec_rows = _records(dre_screen.get("rows"))
    quality_rows = _records(quality.get("rows"))
    macro = macro_context or {}
    macro_quotes = [
        {"Fator": label, **(value if isinstance(value, dict) else {"Valor": value})}
        for label, value in (macro.get("quotes") or {}).items()
    ]
    if macro.get("di_regime"):
        macro_quotes.append({"Fator": "Curva DI", "Leitura": macro["di_regime"]})
    if macro.get("flow_5d_millions") is not None:
        macro_quotes.append({
            "Fator": "Fluxo estrangeiro B3 · 5 observações",
            "Valor": macro.get("flow_5d_millions"),
            "Unidade": "R$ milhões",
            "Data": macro.get("flow_latest_date"),
        })

    coverage = [
        _coverage_row("Cotações e rotação", report, "Yahoo Finance · histórico diário ajustado"),
        _coverage_row("Screening DRE", dre_screen, ", ".join(dre_screen.get("sources") or [])),
        _coverage_row("Graham e múltiplos", graham, ", ".join(graham.get("sources") or [])),
        _coverage_row("Fluxo / balanço CVM", dcf, dcf.get("source", "CVM · DFP consolidada")),
        _coverage_row("Qualidade ampliada", quality, quality.get("source", "DRE + CVM")),
        {"Conjunto": "DCF · cenário selecionado", "Estado": "Disponível" if dcf_current else "Não calculado nesta sessão", "Registros": 1 if dcf_current else 0, "Fonte": "Premissas atuais da página"},
        {"Conjunto": "Lucro x cotação", "Estado": "Disponível" if _records((profit_price or {}).get("rows")) else "Não carregado", "Registros": len(_records((profit_price or {}).get("rows"))), "Fonte": (profit_price or {}).get("income_source", "")},
    ]
    metadata = [
        {"Campo": "Terminal", "Valor": "B3"},
        {"Campo": "Exportado em UTC", "Valor": datetime.now(timezone.utc).replace(microsecond=0).isoformat()},
        {"Campo": "Snapshot de cotações", "Valor": report.get("updated_at")},
        {"Campo": "Exercícios DRE", "Valor": dre_screen.get("as_of")},
        {"Campo": "CVM · exercício mais recente", "Valor": dcf.get("latest_full_year")},
        {"Campo": "Cobertura do universo B3", "Valor": json.dumps(report.get("coverage") or {}, ensure_ascii=False)},
        {"Campo": "Observação", "Valor": "O arquivo reúne somente dados já carregados ou calculados nesta sessão; não dispara novas coletas."},
    ]
    sheets: dict[str, list[dict[str, Any]]] = {
        "Metadados": metadata,
        "Cobertura": coverage,
        "Cotacoes": market_rows,
        "Rotacao Setorial": sector_rows,
        "Contexto Macro": macro_quotes,
        "Screening DRE": sec_rows,
        "DRE Historico": _history_records(sec_rows, "annual_history"),
        "Graham": _records(graham.get("rows")),
        "CVM Empresas": [_without(row, "history", "balance_history") for row in dcf_rows],
        "CVM Fluxo": _history_records(dcf_rows, "history"),
        "CVM Balanco": _history_records(dcf_rows, "balance_history"),
        "Quant Qualidade": quality_rows,
        "Lucro x Cotacao": _records((profit_price or {}).get("rows")),
    }
    if dcf_current:
        scenario = dcf_current.get("scenario") or {}
        sheets["DCF Cenario"] = [{
            "Ativo": dcf_current.get("symbol"),
            "Empresa": dcf_current.get("name"),
            "Preco de mercado": dcf_current.get("market_price"),
            "Data do preco": dcf_current.get("market_date"),
            "Selic %": dcf_current.get("risk_free_pct"),
            "Beta": dcf_current.get("beta"),
            "ERP %": dcf_current.get("erp_pct"),
            "Ke %": dcf_current.get("cost_of_equity_pct"),
            "Crescimento FCF %": dcf_current.get("forecast_growth_pct"),
            "Crescimento terminal %": dcf_current.get("terminal_growth_pct"),
            "Acoes usadas": dcf_current.get("shares"),
            **{f"Cenario · {key}": value for key, value in scenario.items() if not isinstance(value, (list, dict))},
        }]
        sheets["DCF Projecoes"] = _records(scenario.get("projections"))
        sheets["DCF Sensibilidade"] = _records(dcf_current.get("sensitivity"))
    return {name: rows for name, rows in sheets.items() if rows}


def build_terminal_us_export_sheets(
    *,
    report: dict[str, Any] | None,
    sec_data: dict[str, Any] | None,
    dre_screen: dict[str, Any] | None,
    graham: dict[str, Any] | None,
    dcf: dict[str, Any] | None,
    quality: dict[str, Any] | None,
    profit_price: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    report, sec_data, dre_screen = report or {}, sec_data or {}, dre_screen or {}
    graham, dcf, quality = graham or {}, dcf or {}, quality or {}
    market_rows = _records(report.get("rows"))
    sec_companies = _records(sec_data.get("companies"))
    sec_facts, sec_history = [], []
    for company in sec_companies:
        for metric, fact in (company.get("annual_facts") or {}).items():
            if isinstance(fact, dict):
                sec_facts.append({"symbol": company.get("symbol"), "name": company.get("name"), "metric": metric, **fact})
        for metric, observations in (company.get("annual_history") or {}).items():
            for item in _records(observations):
                sec_history.append({"symbol": company.get("symbol"), "name": company.get("name"), "metric": metric, **item})
    coverage = [
        _coverage_row("Cotações e rotação", report, "Yahoo Finance · histórico diário ajustado"),
        _coverage_row("Fatos SEC", {"rows": sec_companies}, sec_data.get("source", "SEC EDGAR · CompanyFacts")),
        _coverage_row("Screening DRE", dre_screen, dre_screen.get("source", "SEC EDGAR")),
        _coverage_row("Graham", graham, "Fatos anuais SEC + fechamento diário"),
        _coverage_row("DCF", dcf, "Fatos anuais SEC + fechamentos diários"),
        _coverage_row("Qualidade ampliada", quality, quality.get("source", "SEC EDGAR")),
        {"Conjunto": "Lucro x cotação", "Estado": "Disponível" if _records((profit_price or {}).get("rows")) else "Não carregado", "Registros": len(_records((profit_price or {}).get("rows"))), "Fonte": "SEC + Yahoo Finance"},
    ]
    metadata = [
        {"Campo": "Terminal", "Valor": "EUA"},
        {"Campo": "Exportado em UTC", "Valor": datetime.now(timezone.utc).replace(microsecond=0).isoformat()},
        {"Campo": "Snapshot de cotações", "Valor": report.get("updated_at")},
        {"Campo": "Snapshot SEC", "Valor": sec_data.get("captured_at")},
        {"Campo": "Cobertura do universo", "Valor": json.dumps(report.get("coverage") or {}, ensure_ascii=False)},
        {"Campo": "Observação", "Valor": "O arquivo reúne somente dados já carregados ou calculados nesta sessão; não dispara novas coletas."},
    ]
    sheets: dict[str, list[dict[str, Any]]] = {
        "Metadados": metadata,
        "Cobertura": coverage,
        "Cotacoes": market_rows,
        "Rotacao Setorial": _records(report.get("sectors")),
        "Screening DRE": _records(dre_screen.get("rows")),
        "SEC Fatos": sec_facts,
        "SEC Historico": sec_history,
        "Graham": _records(graham.get("rows")),
        "DCF": _records(dcf.get("rows")),
        "DCF Premissas": [{"Premissa": key, "Valor": value} for key, value in (dcf.get("assumptions") or {}).items()],
        "Quant Qualidade": _records(quality.get("rows")),
        "Lucro x Cotacao": _records((profit_price or {}).get("rows")),
    }
    return {name: rows for name, rows in sheets.items() if rows}


def build_excel_workbook(sheets: dict[str, list[dict[str, Any]]]) -> bytes:
    """Return an XLSX workbook with readable, filterable sheets and safe cells."""
    import pandas as pd
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for raw_name, rows in sheets.items():
            name = raw_name[:31]
            safe_rows = []
            for row in rows:
                safe_row = {}
                for key, value in row.items():
                    if hasattr(value, "item"):
                        try:
                            value = value.item()
                        except (ValueError, AttributeError):
                            pass
                    if isinstance(value, (dict, list, tuple, set)):
                        value = json.dumps(value, ensure_ascii=False, default=str)
                    elif isinstance(value, (datetime, date)):
                        value = value.isoformat()
                    elif isinstance(value, float) and not math.isfinite(value):
                        value = None
                    elif isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
                        value = "'" + value
                    safe_row[str(key)] = value
                safe_rows.append(safe_row)
            if not safe_rows:
                continue
            frame = pd.DataFrame(safe_rows)
            frame.to_excel(writer, sheet_name=name, index=False)
            worksheet = writer.sheets[name]
            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions
            for cell in worksheet[1]:
                cell.fill = PatternFill("solid", fgColor="17324D")
                cell.font = Font(color="FFFFFF", bold=True)
                cell.alignment = Alignment(wrap_text=True, vertical="center")
            worksheet.row_dimensions[1].height = 30
            for column_cells in worksheet.columns:
                column_index = column_cells[0].column
                width = min(48, max(12, max(len(str(cell.value or "")) for cell in column_cells) + 2))
                worksheet.column_dimensions[get_column_letter(column_index)].width = width
    return output.getvalue()
