"""Build readable PDF reports for the equity terminals."""

from __future__ import annotations

import io
import html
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
    fii_data = report.get("fiis") if isinstance(report.get("fiis"), dict) else {}
    fii_rows = _records(fii_data.get("rows"))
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
        {"Conjunto": "IFIX e FIIs", "Estado": "Disponível" if fii_rows else "Não carregado / sem observações", "Registros": len(fii_rows), "Fonte": f"Carteira: {fii_data.get('constituent_source') or 'B3'} · IFIX: {fii_data.get('benchmark_source') or 'Yahoo Finance'} · FIIs: {fii_data.get('quote_source') or 'Yahoo Finance'}"},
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
        {"Campo": "Cobertura IFIX", "Valor": json.dumps(fii_data.get("coverage") or {}, ensure_ascii=False)},
        {"Campo": "Observação", "Valor": "O arquivo reúne somente dados já carregados ou calculados nesta sessão; não dispara novas coletas."},
    ]
    sheets: dict[str, list[dict[str, Any]]] = {
        "Metadados": metadata,
        "Cobertura": coverage,
        "Metodos e premissas": [
            {"Modelo": "Fórmula de Graham", "Cálculo": "√(22,5 × LPA × VPA)", "Leitura": "Referência simplificada; só é calculada com LPA e VPA positivos. Não é valuation completo nem recomendação."},
            {"Modelo": "Score de valuation", "Cálculo": "Percentis relativos: 60% diferença para Graham, 20% P/L e 20% P/VP", "Leitura": "Comparação relativa à cesta; fatores ausentes não recebem nota."},
            {"Modelo": "DCF · FCFE proxy", "Cálculo": "VP = soma[FCF_t/(1+Ke)^t] + VP[FCF_5*(1+gT)/(Ke-gT)]; valor por ação = equity/ações", "Leitura": "FCF e premissas vêm da página; fluxo e cobertura dependem dos dados CVM. É um cenário exploratório, não preço-alvo validado."},
            {"Modelo": "Qualidade fundamentalista", "Cálculo": "Percentis relativos de caixa, rentabilidade, crescimento e balanço", "Leitura": "Score comparativo, não probabilidade de retorno."},
            {"Modelo": "Quant de FIIs", "Cálculo": "Retornos em 1/5/21/63 pregões, diferença contra IFIX, amplitude, volatilidade realizada, drawdown e proxy de giro", "Leitura": "Rankings descritivos calculados sobre fechamentos ajustados; não são recomendação. Proxy de giro não substitui volume financeiro oficial."},
        ],
        "Cotacoes": market_rows,
        "Rotacao Setorial": sector_rows,
        "IFIX FIIs": fii_rows,
        "Quant IFIX": [{
            "IFIX · preço": (fii_data.get("benchmark") or {}).get("price"),
            "IFIX · dia %": ((fii_data.get("benchmark") or {}).get("return_1d")),
            "IFIX · 5 pregões %": ((fii_data.get("benchmark") or {}).get("return_5d")),
            "IFIX · 21 pregões %": ((fii_data.get("benchmark") or {}).get("return_21d")),
            "IFIX · 63 pregões %": ((fii_data.get("benchmark") or {}).get("return_63d")),
            "FIIs cobertos": (fii_data.get("coverage") or {}).get("available"),
            "FIIs alinhados ao IFIX": (fii_data.get("coverage") or {}).get("aligned"),
            "Universo IFIX": (fii_data.get("coverage") or {}).get("universe"),
            "Amplitude semanal %": (fii_data.get("breadth") or {}).get("5d"),
            "Mediana semanal %": (fii_data.get("median_return") or {}).get("5d"),
            "Acima do IFIX": (fii_data.get("weekly_relative") or {}).get("outperforming"),
            "Relativo mediano · p.p.": (fii_data.get("weekly_relative") or {}).get("median_pp"),
            "Fonte da carteira": fii_data.get("constituent_source"),
            "Data da carteira": fii_data.get("constituent_date"),
            "Fonte da série do IFIX": fii_data.get("benchmark_source"),
        }] if fii_data else [],
        "FIIs Risco Liquidez": [{
            "Ativo": row.get("symbol"),
            "Nome": row.get("name"),
            "Volatilidade realizada 21d anualizada %": row.get("volatility_21d_annualized"),
            "Drawdown maximo 63d %": row.get("max_drawdown_63d"),
            "Proxy giro mediano 20d BRL": row.get("turnover_proxy_20d_brl"),
            "Tendencia 20/50": row.get("trend"),
        } for row in fii_rows],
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
        "Metodos e premissas": [
            {"Modelo": "Fórmula de Graham", "Cálculo": "√(22,5 × LPA × VPA)", "Leitura": "Referência simplificada com dados anuais da SEC e fechamento disponível; não é valuation completo."},
            {"Modelo": "P/L e P/VP", "Cálculo": "Preço ÷ LPA; preço ÷ VPA", "Leitura": "Múltiplos contábeis comparativos; valores ausentes ou não positivos não são forçados."},
            {"Modelo": "DCF · fluxo de caixa", "Cálculo": "FCF = CFO − CAPEX; VP = soma[FCF_t/(1+WACC)^t] + VP[FCF_5*(1+gT)/(WACC-gT)]; valor/ação = (EV + caixa − dívida)/ações", "Leitura": "Projeção de 5 anos com premissas exibidas no relatório; instituições financeiras são excluídas deste proxy."},
            {"Modelo": "Qualidade fundamentalista", "Cálculo": "Percentis relativos de caixa, rentabilidade, crescimento e balanço", "Leitura": "Score comparativo, não probabilidade de retorno."},
        ],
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


_SECTION_TITLES = {
    "Metadados": "Identificação do relatório",
    "Cobertura": "Cobertura dos dados e módulos",
    "Metodos e premissas": "Fórmulas e premissas dos modelos",
    "Cotacoes": "Cotações e desempenho dos ativos",
    "Rotacao Setorial": "Rotação setorial",
    "IFIX FIIs": "Desempenho e rankings dos FIIs",
    "Quant IFIX": "Amplitude e comparação com o IFIX",
    "FIIs Risco Liquidez": "Risco, drawdown e proxy de liquidez dos FIIs",
    "Contexto Macro": "Contexto macroeconômico",
    "Screening DRE": "Screening de resultados",
    "DRE Historico": "Histórico de resultados",
    "Graham": "Fórmula de Graham e múltiplos",
    "CVM Empresas": "Empresas e dados-base da CVM",
    "CVM Fluxo": "Fluxo de caixa histórico · CVM",
    "CVM Balanco": "Balanço histórico · CVM",
    "SEC Fatos": "Fundamentos anuais · SEC",
    "SEC Historico": "Histórico fundamentalista · SEC",
    "Quant Qualidade": "Quant de qualidade fundamentalista",
    "Lucro x Cotacao": "Lucro e comportamento da cotação",
    "DCF Cenario": "DCF · cenário selecionado",
    "DCF Projecoes": "DCF · projeções de fluxo de caixa",
    "DCF Sensibilidade": "DCF · análise de sensibilidade",
    "DCF": "DCF · cenários por ativo",
    "DCF Premissas": "DCF · premissas utilizadas",
}

_FIELD_TITLES = {
    "symbol": "Ativo", "ticker": "Código do ativo", "name": "Empresa",
    "price": "Preço de referência", "market_price": "Preço de mercado",
    "sector": "Setor", "class": "Classe", "weekly": "Retorno · 5 pregões (%)",
    "monthly": "Retorno · 21 pregões (%)", "graham_price": "Referência Graham",
    "graham_discount_pct": "Diferença para Graham (%)", "graham_upside_pct": "Distância até Graham (%)",
    "margin_pct": "Diferença para Graham (%)", "eps": "LPA", "bvps": "VPA",
    "pe": "P/L", "pb": "P/VP", "quality_score": "Score de qualidade",
    "valuation_score": "Score de valuation", "score": "Score relativo",
    "status": "Leitura do modelo", "classification": "Classificação",
    "period_end": "Fim do período", "reference_period": "Período de referência",
    "price_basis": "Base de preço", "source": "Fonte", "source_timestamp": "Data da observação",
    "updated_at": "Atualizado em", "captured_at": "Capturado em", "latest_period": "Período mais recente",
    "annual_history": "Histórico anual", "balance_history": "Histórico de balanço",
    "history": "Histórico", "formula": "Fórmula", "coverage": "Cobertura",
    "fcf": "Fluxo de caixa livre", "fcf_proxy": "Proxy de fluxo de caixa livre",
    "dcf_price": "Valor DCF por ação", "upside_pct": "Diferença para o preço (%)",
    "graham_status": "Leitura Graham", "factor_coverage": "Fatores cobertos",
    "comparison_basis": "Base de comparação", "drivers": "Fatores observados",
    "weekly_relative": "Força relativa · 5 pregões (%)", "monthly_relative": "Força relativa · 21 pregões (%)",
    "weekly_breadth": "Amplitude · 5 pregões (%)", "monthly_breadth": "Amplitude · 21 pregões (%)",
    "weekly_leader_share": "Participação do líder · semana (%)", "monthly_leader_share": "Participação do líder · mês (%)",
    "wacc_pct": "WACC (%)", "fcf_growth_pct": "Crescimento do FCF (%)",
    "terminal_growth_pct": "Crescimento terminal (%)", "projection_years": "Anos projetados",
    "value_per_share": "Valor estimado por ação", "equity_value": "Valor do equity",
    "terminal_share_pct": "Participação do valor terminal (%)", "base_fcf": "FCF-base",
    "terminal_value": "Valor terminal", "terminal_present_value": "Valor presente terminal",
    "forecast_pv": "Valor presente das projeções", "risk_free_pct": "Taxa livre de risco (%)",
    "cost_of_equity_pct": "Custo de equity (%)", "forecast_growth_pct": "Crescimento projetado (%)",
    "erp_pct": "Prêmio de risco de mercado (%)", "beta": "Beta", "shares": "Ações utilizadas",
}


def _plain_value(value: Any) -> str:
    if value is None:
        return "—"
    if hasattr(value, "item"):
        try:
            value = value.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        text = f"{value:,.4f}".rstrip("0").rstrip(".")
        return text.replace(",", "\0").replace(".", ",").replace("\0", ".")
    if isinstance(value, int):
        return f"{value:,}".replace(",", ".")
    if isinstance(value, (dict, list, tuple, set)):
        return json.dumps(value, ensure_ascii=False, default=str, separators=(", ", ": "))
    return str(value)


def _field_title(raw: Any) -> str:
    key = str(raw)
    if key in _FIELD_TITLES:
        return _FIELD_TITLES[key]
    return key.replace("_", " ").strip().capitalize()


def _column_chunks(columns: list[str], *, max_columns: int = 6) -> list[list[str]]:
    if len(columns) <= max_columns:
        return [columns]
    identity = []
    for candidate in ("symbol", "name", "Ativo", "Empresa", "ticker"):
        match = next((column for column in columns if column == candidate), None)
        if match and match not in identity:
            identity.append(match)
        if len(identity) == 2:
            break
    remainder = [column for column in columns if column not in identity]
    chunk_size = max(1, max_columns - len(identity))
    return [identity + remainder[index:index + chunk_size] for index in range(0, len(remainder), chunk_size)]


def _column_widths(columns: list[str], available_width: float) -> list[float]:
    weights = []
    for column in columns:
        key = str(column).lower()
        if key in {"symbol", "ticker", "ativo"}:
            weights.append(0.65)
        elif key in {"name", "empresa"}:
            weights.append(1.45)
        else:
            weights.append(min(1.6, max(0.8, len(_field_title(column)) / 18)))
    total = sum(weights) or 1
    return [available_width * weight / total for weight in weights]


def build_terminal_report_pdf(*, title: str, sections: dict[str, list[dict[str, Any]]]) -> bytes:
    """Render all loaded report sections as a paginated, landscape PDF."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    navy = colors.HexColor("#17324D")
    ink = colors.HexColor("#17212B")
    muted = colors.HexColor("#637381")
    pale = colors.HexColor("#EAF2F6")
    line = colors.HexColor("#D4DEE5")
    output = io.BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(
        output, pagesize=page_size, leftMargin=12 * mm, rightMargin=12 * mm,
        topMargin=18 * mm, bottomMargin=15 * mm, title=title,
        author="Terminal TTS", subject="Relatório completo de dados e modelos quantitativos",
    )
    base = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle("ReportTitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=navy, alignment=TA_LEFT, spaceAfter=3 * mm),
        "subtitle": ParagraphStyle("ReportSubtitle", parent=base["Normal"], fontName="Helvetica", fontSize=9, leading=13, textColor=muted, spaceAfter=5 * mm),
        "group": ParagraphStyle("GroupHeading", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=navy, spaceBefore=5 * mm, spaceAfter=2 * mm, keepWithNext=True),
        "section": ParagraphStyle("SectionHeading", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=ink, spaceBefore=3 * mm, spaceAfter=1.5 * mm, keepWithNext=True),
        "body": ParagraphStyle("TableBody", parent=base["BodyText"], fontName="Helvetica", fontSize=7.2, leading=9, textColor=ink, wordWrap="CJK"),
        "small": ParagraphStyle("SmallNote", parent=base["BodyText"], fontName="Helvetica", fontSize=7.5, leading=10, textColor=muted, spaceAfter=2 * mm),
        "header": ParagraphStyle("TableHeader", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7.2, leading=8.5, textColor=colors.white, alignment=TA_LEFT, wordWrap="CJK"),
        "metric_label": ParagraphStyle("MetricLabel", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7, leading=8, textColor=muted, alignment=TA_CENTER),
        "metric_value": ParagraphStyle("MetricValue", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=12, leading=14, textColor=navy, alignment=TA_CENTER),
    }

    def on_page(canvas, page_doc):
        canvas.saveState()
        page_width, page_height = page_size
        canvas.setStrokeColor(line)
        canvas.setLineWidth(0.6)
        canvas.line(page_doc.leftMargin, page_height - 12 * mm, page_width - page_doc.rightMargin, page_height - 12 * mm)
        canvas.setFont("Helvetica-Bold", 7.5)
        canvas.setFillColor(navy)
        canvas.drawString(page_doc.leftMargin, page_height - 9 * mm, "TERMINAL TTS  |  RELATÓRIO OPERACIONAL")
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(muted)
        canvas.drawRightString(page_width - page_doc.rightMargin, page_height - 9 * mm, title)
        canvas.line(page_doc.leftMargin, 10 * mm, page_width - page_doc.rightMargin, 10 * mm)
        canvas.drawString(page_doc.leftMargin, 6.5 * mm, "Dados e cálculos disponíveis nesta sessão. Campos ausentes permanecem sem estimativa.")
        canvas.drawRightString(page_width - page_doc.rightMargin, 6.5 * mm, f"Página {page_doc.page}")
        canvas.restoreState()

    story = [
        Paragraph(html.escape(title), styles["title"]),
        Paragraph("Relatório consolidado de mercado, fundamentos, valuation e modelos quantitativos carregados no terminal.", styles["subtitle"]),
    ]
    metadata = sections.get("Metadados") or []
    metadata_map = {str(row.get("Campo")): row.get("Valor") for row in metadata if isinstance(row, dict)}
    exported_at = metadata_map.get("Exportado em UTC") or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    data_sections = [name for name, rows in sections.items() if name not in {"Metadados", "Cobertura"} and rows]
    total_records = sum(len(rows) for name, rows in sections.items() if name not in {"Metadados", "Cobertura"})
    coverage_rows = sections.get("Cobertura") or []
    covered = sum(1 for row in coverage_rows if str(row.get("Estado", "")).lower().startswith("disponível"))
    metric_cells = []
    for label, value in (("SEÇÕES", len(data_sections)), ("LINHAS", total_records), ("MÓDULOS COM DADOS", f"{covered}/{len(coverage_rows)}"), ("EXPORTADO", str(exported_at))):
        metric_cells.append([Paragraph(html.escape(label), styles["metric_label"]), Paragraph(html.escape(_plain_value(value)), styles["metric_value"])])
    metric_table = Table([metric_cells], colWidths=[doc.width / 4] * 4)
    metric_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), pale), ("BOX", (0, 0), (-1, -1), 0.6, line),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, line), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([metric_table, Spacer(1, 4 * mm)])

    group_for = {
        "Metadados": "Visão geral", "Cobertura": "Visão geral",
        "Cotacoes": "Mercado", "Rotacao Setorial": "Mercado", "Contexto Macro": "Mercado",
        "Screening DRE": "Fundamentos", "DRE Historico": "Fundamentos", "CVM Empresas": "Fundamentos",
        "CVM Fluxo": "Fundamentos", "CVM Balanco": "Fundamentos", "SEC Fatos": "Fundamentos", "SEC Historico": "Fundamentos",
        "Metodos e premissas": "Valuation e metodologia", "Graham": "Valuation e metodologia", "DCF": "Valuation e metodologia",
        "DCF Cenario": "Valuation e metodologia", "DCF Projecoes": "Valuation e metodologia", "DCF Sensibilidade": "Valuation e metodologia", "DCF Premissas": "Valuation e metodologia",
        "Quant Qualidade": "Quants", "Lucro x Cotacao": "Quants",
    }
    group_order = ["Visão geral", "Mercado", "Fundamentos", "Valuation e metodologia", "Quants"]
    for group in group_order:
        names = [name for name in sections if group_for.get(name, "Quants") == group and sections.get(name)]
        if not names:
            continue
        story.append(Paragraph(html.escape(group), styles["group"]))
        for name in names:
            rows = sections.get(name) or []
            story.append(Paragraph(html.escape(_SECTION_TITLES.get(name, name.replace("_", " "))), styles["section"]))
            if not rows:
                story.append(Paragraph("Sem registros disponíveis nesta sessão.", styles["small"]))
                continue
            columns = list(dict.fromkeys(str(key) for row in rows if isinstance(row, dict) for key in row.keys()))
            if not columns:
                story.append(Paragraph("Sem registros tabulares disponíveis.", styles["small"]))
                continue
            chunks = _column_chunks(columns)
            for chunk_index, chunk in enumerate(chunks, start=1):
                if len(chunks) > 1:
                    story.append(Paragraph(f"Quadro {chunk_index} de {len(chunks)} · campos complementares", styles["small"]))
                table_data = [[Paragraph(html.escape(_field_title(column)), styles["header"]) for column in chunk]]
                for row in rows:
                    cells = []
                    for column in chunk:
                        value = _plain_value(row.get(column)) if isinstance(row, dict) else "—"
                        value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
                        cells.append(Paragraph(html.escape(value).replace("&lt;br/&gt;", "<br/>"), styles["body"]))
                    table_data.append(cells)
                table = LongTable(table_data, colWidths=_column_widths(chunk, doc.width), repeatRows=1, hAlign="LEFT")
                table.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F7F9")]),
                    ("GRID", (0, 0), (-1, -1), 0.35, line), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]))
                story.extend([table, Spacer(1, 2 * mm)])

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return output.getvalue()
