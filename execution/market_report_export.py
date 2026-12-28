"""Export selected operational Market Reports without fetching new data."""

from __future__ import annotations

from datetime import datetime
from html import escape
from io import BytesIO
import math
import re
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from execution.market_report_sources import market_report_asset_name, replace_market_report_asset_codes


NAVY = colors.HexColor("#111923")
NAVY_LIGHT = colors.HexColor("#1B2733")
GOLD = colors.HexColor("#D4AE4A")
INK = colors.HexColor("#19232D")
MUTED = colors.HexColor("#637180")
PALE = colors.HexColor("#F1F4F6")


def _display(value: Any, fallback: str = "—") -> str:
    if value is None or value == "":
        return fallback
    return str(value)


def market_report_public_text(report: dict[str, Any]) -> str:
    """Reader-facing narrative without instrument codes or quote-source attribution."""
    snapshot = market_report_visual_snapshot(report) or {}
    quotes = [
        quote
        for section in snapshot.get("sections", []) if isinstance(section, dict)
        for quote in section.get("selected", []) if isinstance(quote, dict)
    ]
    text = replace_market_report_asset_codes(report.get("report") or "Relatório sem conteúdo.", quotes)
    providers = r"Yahoo\s+Finance|Hyperliquid|BingX|Binance(?:US)?|OKX|Deribit|TradingView|Investing\.com|Koyfin|WebSocket|\bREST\b"
    text = re.sub(
        rf"\b(?:fonte(?:s)?(?:\s+de\s+dados)?|provedor(?:es)?(?:\s+de\s+dados)?|dados?)\s*:?\s*(?:obtidos?|extraídos?|coletados?)?\s*(?:do|da|de|pela|pelo|via)?\s*(?:{providers})\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(rf"\b(?:obtido(?:s)?|extraído(?:s)?|coletado(?:s)?|via|pela|pelo|de|da|do|segundo)\s+(?:{providers})\b", "", text, flags=re.IGNORECASE)
    text = re.sub(rf"\s+(?:e|ou)\s+(?:{providers})\b", "", text, flags=re.IGNORECASE)
    text = re.sub(rf"\b(?:{providers})\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"[ \t]+([,.;:])", r"\1", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    return text.strip()


def build_market_report_markdown(report: dict[str, Any]) -> str:
    """Return a portable Markdown copy with metadata from the selected report."""
    lines = [
        "# Market Report · Relatório operacional",
        "",
        f"- **Leitura:** {_display(report.get('slot_label', report.get('slot')))}",
        f"- **Data:** {_display(report.get('date'))}",
        f"- **Atualizado em:** {_display(report.get('updated_at'))}",
        f"- **Regime global:** {_display(report.get('macro_regime'))}",
        f"- **Score macro:** {_display(report.get('macro_score'))}",
        f"- **Confiança:** {_display(report.get('confidence'))}",
        f"- **Cobertura macro:** {_display(report.get('coverage_pct'))}%" if report.get("coverage_pct") is not None else "- **Cobertura macro:** —",
        "",
        "---",
        "",
        market_report_public_text(report),
        "",
        "---",
        "Exportado do TTS Dashboard. Leitura informativa baseada nos dados registrados nesta execução.",
    ]
    return "\n".join(lines)


def market_report_filename(report: dict[str, Any], extension: str) -> str:
    date = re.sub(r"[^0-9-]", "", str(report.get("date") or "relatorio")) or "relatorio"
    slot = re.sub(r"[^a-zA-Z0-9_-]", "-", str(report.get("slot") or "leitura")).strip("-") or "leitura"
    return f"market-report-{date}-{slot}.{extension.lstrip('.')}"


def market_report_visual_snapshot(report: dict[str, Any]) -> dict[str, Any] | None:
    snapshot = report.get("visual_snapshot") if isinstance(report, dict) else None
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("sections"), list):
        return None
    return snapshot


def market_report_visual_quotes(report: dict[str, Any], section_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """Return fresh quote observations only; stale values never enter live-style charts."""
    snapshot = market_report_visual_snapshot(report) or {}
    rows = []
    for section in snapshot.get("sections", []):
        if not isinstance(section, dict) or (section_keys and section.get("key") not in section_keys):
            continue
        for quote in section.get("selected", []):
            if not isinstance(quote, dict) or quote.get("state") != "fresh":
                continue
            try:
                change = float(quote.get("change"))
            except (TypeError, ValueError, OverflowError):
                change = None
            try:
                change_bps = float(quote.get("change_bps"))
            except (TypeError, ValueError, OverflowError):
                change_bps = None
            if change is not None and math.isfinite(change):
                rows.append({**quote, "change": change})
            elif change_bps is not None and math.isfinite(change_bps):
                rows.append({**quote, "change_bps": change_bps})
    return rows


def market_report_visual_thesis(report: dict[str, Any]) -> str:
    text = market_report_public_text(report)
    match = re.search(r"^###\s+Panorama operacional\s*\n(.*?)(?=\n###\s|\Z)", text, flags=re.M | re.S | re.I)
    candidate = match.group(1) if match else ""
    if not candidate:
        candidate = next((line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")), "")
    candidate = re.sub(r"[*_`#>-]", "", candidate)
    candidate = re.sub(r"\s+", " ", candidate).strip()
    return candidate[:560] + ("…" if len(candidate) > 560 else "")


def _inline_markup(text: str) -> str:
    safe = escape(text, quote=False)
    safe = re.sub(r"`([^`]+)`", r'<font name="Courier">\1</font>', safe)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe)
    safe = re.sub(r"__(.+?)__", r"<b>\1</b>", safe)
    safe = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", safe)
    return safe


def _markdown_blocks(text: str, styles: dict[str, ParagraphStyle]) -> list[Any]:
    story: list[Any] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        if line.startswith("|"):
            table_lines = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                row = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in row):
                    table_lines.append(row)
                index += 1
            if table_lines:
                width = max(map(len, table_lines))
                data = [[Paragraph(_inline_markup(cell), styles["table_cell"]) for cell in row + [""] * (width - len(row))] for row in table_lines]
                table = Table(data, repeatRows=1, hAlign="LEFT")
                table.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY_LIGHT),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("BACKGROUND", (0, 1), (-1, -1), PALE),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D7DEE4")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]))
                story.extend([table, Spacer(1, 5)])
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            level = min(len(heading.group(1)), 3)
            story.append(Paragraph(_inline_markup(heading.group(2)), styles[f"h{level}"]))
        elif line.startswith(("- ", "* ", "+ ")):
            story.append(Paragraph("• " + _inline_markup(line[2:]), styles["bullet"]))
        elif re.match(r"^\d+[.)]\s+", line):
            story.append(Paragraph(_inline_markup(line), styles["bullet"]))
        elif line in {"---", "___", "***"}:
            story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#D7DEE4"), spaceBefore=3, spaceAfter=5))
        else:
            story.append(Paragraph(_inline_markup(line), styles["body"]))
        index += 1
    return story


def build_market_report_pdf(report: dict[str, Any]) -> bytes:
    """Create a styled PDF from one already-persisted report snapshot."""
    output = BytesIO()
    doc = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=17 * mm,
        leftMargin=17 * mm,
        topMargin=31 * mm,
        bottomMargin=19 * mm,
        title="TTS Market Report",
        author="TTS Dashboard",
    )
    base = getSampleStyleSheet()
    styles = {
        "body": ParagraphStyle("ReportBody", parent=base["BodyText"], fontName="Helvetica", fontSize=9, leading=13, textColor=INK, spaceAfter=6, alignment=TA_LEFT),
        "bullet": ParagraphStyle("ReportBullet", parent=base["BodyText"], fontName="Helvetica", fontSize=9, leading=13, textColor=INK, leftIndent=10, firstLineIndent=-8, spaceAfter=4),
        "h1": ParagraphStyle("ReportH1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=14, leading=18, textColor=NAVY, spaceBefore=11, spaceAfter=6),
        "h2": ParagraphStyle("ReportH2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY_LIGHT, spaceBefore=9, spaceAfter=4),
        "h3": ParagraphStyle("ReportH3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=NAVY_LIGHT, spaceBefore=7, spaceAfter=3),
        "table_cell": ParagraphStyle("ReportTableCell", parent=base["BodyText"], fontName="Helvetica", fontSize=7.5, leading=10, textColor=INK),
        "metric_label": ParagraphStyle("MetricLabel", parent=base["BodyText"], fontName="Helvetica-Bold", fontSize=7, leading=9, textColor=MUTED),
        "metric_value": ParagraphStyle("MetricValue", parent=base["BodyText"], fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=NAVY),
    }

    def draw_chrome(canvas, document):
        canvas.saveState()
        page_width, page_height = A4
        canvas.setFillColor(NAVY)
        canvas.rect(0, page_height - 23 * mm, page_width, 23 * mm, stroke=0, fill=1)
        canvas.setFillColor(GOLD)
        canvas.rect(0, page_height - 24 * mm, page_width, 1 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 15)
        canvas.drawString(17 * mm, page_height - 12 * mm, "TTS  |  MARKET REPORT")
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#D5DDE5"))
        canvas.drawString(17 * mm, page_height - 18 * mm, "Relatório operacional por mercado")
        canvas.setStrokeColor(colors.HexColor("#D7DEE4"))
        canvas.line(17 * mm, 13 * mm, page_width - 17 * mm, 13 * mm)
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 7)
        canvas.drawString(17 * mm, 8 * mm, "TTS Dashboard · Informativo; não constitui recomendação de investimento")
        canvas.drawRightString(page_width - 17 * mm, 8 * mm, f"Página {document.page}")
        canvas.restoreState()

    story: list[Any] = []
    date = _display(report.get("date"))
    slot = _display(report.get("slot_label", report.get("slot")))
    updated = _display(report.get("updated_at"))
    story.append(Paragraph(_inline_markup(f"{slot} · {date}"), ParagraphStyle("ReportSubhead", parent=styles["h1"], fontSize=15, leading=18, spaceBefore=0, spaceAfter=3)))
    story.append(Paragraph(f"Atualizado em {escape(updated)}", ParagraphStyle("ReportMeta", parent=styles["body"], fontSize=8, textColor=MUTED, spaceAfter=10)))

    metric_items = [
        ("REGIME GLOBAL", _display(report.get("macro_regime"))),
        ("SCORE MACRO", f"{report['macro_score']:+.1f}" if isinstance(report.get("macro_score"), (int, float)) else "—"),
        ("CONFIANÇA", _display(report.get("confidence"))),
        ("COBERTURA MACRO", f"{report['coverage_pct']:.0f}%" if isinstance(report.get("coverage_pct"), (int, float)) else "—"),
    ]
    metric_data = [[Paragraph(label, styles["metric_label"]) for label, _ in metric_items], [Paragraph(escape(value), styles["metric_value"]) for _, value in metric_items]]
    metric_table = Table(metric_data, colWidths=[(A4[0] - 34 * mm) / 4] * 4)
    metric_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PALE),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#D7DEE4")),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D7DEE4")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([metric_table, Spacer(1, 7)])
    quality = report.get("data_quality") if isinstance(report.get("data_quality"), dict) else {}
    details = [
        f"Ativos com variação comparável: {report.get('quote_fresh_count', '—')}/{report.get('quote_total_count', '—')}",
        f"Motores de página utilizáveis: {report.get('page_usable_count', '—')}/{report.get('page_total_count', '—')}",
    ]
    if quality:
        details.append(f"Cotações atrasadas: {len(quality.get('stale_assets') or [])}")
    story.append(Paragraph(escape("  ·  ".join(details)), ParagraphStyle("ReportDetails", parent=styles["body"], fontSize=7.5, textColor=MUTED, spaceAfter=7)))
    story.append(HRFlowable(width="100%", thickness=1, color=GOLD, spaceBefore=2, spaceAfter=7))
    story.extend(_markdown_blocks(market_report_public_text(report), styles))
    doc.build(story, onFirstPage=draw_chrome, onLaterPages=draw_chrome)
    return output.getvalue()


def _chart_png(rows: list[dict[str, Any]], title: str, key: str, suffix: str) -> BytesIO | None:
    values = []
    for row in rows:
        value = row.get(key)
        if isinstance(value, (int, float)) and math.isfinite(value):
            values.append((market_report_asset_name(row), float(value)))
    if not values:
        return None
    values = sorted(values, key=lambda item: abs(item[1]), reverse=True)[:9]
    values.reverse()
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(7.2, max(1.7, 0.35 * len(values) + 0.6)), dpi=140, facecolor="#FFFFFF")
    axis = figure.add_subplot(111)
    axis.set_facecolor("#FFFFFF")
    labels = [name for name, _ in values]
    numbers = [value for _, value in values]
    axis.barh(labels, numbers, color=["#D9485F" if value > 0 and suffix == " bps" else "#1E9E73" if value > 0 else "#1E9E73" if value < 0 and suffix == " bps" else "#D9485F" for value in numbers], height=0.62)
    axis.axvline(0, color="#526170", linewidth=0.8)
    axis.set_title(title, loc="left", fontsize=10, fontweight="bold", color="#19232D", pad=8)
    axis.tick_params(axis="both", labelsize=7, colors="#344150", length=0)
    axis.grid(axis="x", color="#E1E7EB", linewidth=0.55)
    axis.set_axisbelow(True)
    for spine in axis.spines.values():
        spine.set_visible(False)
    span = max(max(abs(value) for value in numbers), 0.1)
    axis.set_xlim(-span * 1.3, span * 1.3)
    for index, value in enumerate(numbers):
        axis.text(value + (span * 0.035 if value >= 0 else -span * 0.035), index, f"{value:+.2f}{suffix}", va="center", ha="left" if value >= 0 else "right", fontsize=7, color="#19232D")
    figure.tight_layout(pad=0.7)
    image = BytesIO()
    FigureCanvasAgg(figure).print_png(image)
    image.seek(0)
    return image


def build_market_report_visual_pdf(report: dict[str, Any]) -> bytes:
    """Create a landscape visual report from the selected persisted snapshot."""
    snapshot = market_report_visual_snapshot(report)
    if snapshot is None:
        return build_market_report_pdf(report)

    output = BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(output, pagesize=page_size, rightMargin=12 * mm, leftMargin=12 * mm, topMargin=25 * mm, bottomMargin=15 * mm, title="TTS Market Report Visual", author="TTS Dashboard")
    base = getSampleStyleSheet()
    body = ParagraphStyle("VisualBody", parent=base["BodyText"], fontName="Helvetica", fontSize=7.4, leading=9.5, textColor=INK, spaceAfter=3)
    heading = ParagraphStyle("VisualHeading", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=10, leading=12, textColor=NAVY, spaceBefore=5, spaceAfter=4)
    small = ParagraphStyle("VisualSmall", parent=body, fontSize=6.5, leading=8)

    def draw_chrome(canvas, document):
        canvas.saveState()
        width, height = page_size
        canvas.setFillColor(NAVY)
        canvas.rect(0, height - 19 * mm, width, 19 * mm, fill=1, stroke=0)
        canvas.setFillColor(GOLD)
        canvas.rect(0, height - 20 * mm, width, 1 * mm, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 13)
        canvas.drawString(12 * mm, height - 10 * mm, "TTS  |  MARKET REPORT · PAINEL VISUAL")
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#D5DDE5"))
        canvas.drawRightString(width - 12 * mm, height - 10 * mm, f"{_display(report.get('date'))} · {_display(report.get('slot_label', report.get('slot')))} · {_display(report.get('updated_at'))}")
        canvas.setStrokeColor(colors.HexColor("#D7DEE4"))
        canvas.line(12 * mm, 10 * mm, width - 12 * mm, 10 * mm)
        canvas.setFont("Helvetica", 6.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(12 * mm, 6 * mm, "TTS Dashboard · Leitura informativa baseada no registro selecionado.")
        canvas.drawRightString(width - 12 * mm, 6 * mm, f"Página {document.page}")
        canvas.restoreState()

    story: list[Any] = []
    thesis = market_report_visual_thesis(report) or "A leitura não contém uma tese textual disponível."
    story.append(Paragraph(f"<b>Tese da leitura:</b> {escape(thesis)}", ParagraphStyle("VisualThesis", parent=body, fontSize=9, leading=12, textColor=NAVY, backColor=PALE, borderColor=colors.HexColor("#D7DEE4"), borderWidth=0.5, borderPadding=7, spaceAfter=7)))
    summary_cells = [
        ("REGIME", _display(report.get("macro_regime"))),
        ("CONFIANÇA", _display(report.get("confidence"))),
        ("COBERTURA MACRO", f"{report['coverage_pct']:.0f}%" if isinstance(report.get("coverage_pct"), (int, float)) else "—"),
        ("ATIVOS OBSERVADOS", f"{report.get('quote_fresh_count', '—')}/{report.get('quote_total_count', '—')}"),
        ("MOTORES", f"{report.get('page_usable_count', '—')}/{report.get('page_total_count', '—')}"),
    ]
    cards = [[Paragraph(f"<font color='#637180'><b>{escape(label)}</b></font><br/><font size='9'><b>{escape(value)}</b></font>", body) for label, value in summary_cells]]
    summary_table = Table(cards, colWidths=[(page_size[0] - 24 * mm) / len(summary_cells)] * len(summary_cells))
    summary_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PALE), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#D7DEE4")), ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D7DEE4")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.extend([summary_table, Spacer(1, 5)])

    sections = [item for item in snapshot.get("sections", []) if isinstance(item, dict)]
    section_rows = []
    for section in sections:
        quotes = [item for item in section.get("selected", []) if isinstance(item, dict)][:3]
        quote_lines = []
        for quote in quotes:
            name = escape(market_report_asset_name(quote))
            price = quote.get("price")
            price_text = f"{price:,.4f}" if isinstance(price, (int, float)) and abs(price) < 10 else f"{price:,.2f}" if isinstance(price, (int, float)) else "—"
            move = quote.get("change_bps") if quote.get("quote_class") in {"di", "treasury"} else quote.get("change")
            suffix = " bps" if quote.get("quote_class") in {"di", "treasury"} else "%"
            move_text = f" · {move:+.2f}{suffix}" if isinstance(move, (int, float)) else ""
            state = {"last_close": " · último fechamento", "stale": " · referência anterior", "unknown": " · horário não informado"}.get(quote.get("state"), "")
            quote_lines.append(f"<b>{name}</b>: {price_text}{move_text}<font color='#637180'>{escape(state)}</font>")
        reading_text = escape(replace_market_report_asset_codes(section.get("reading") or "Sem leitura registrada.", section.get("selected", [])))
        coverage = f"{section.get('fresh_count', 0)}/{section.get('total', 0)} observações comparáveis"
        content = f"<b>{escape(str(section.get('label') or 'Mercado'))}</b> <font color='#637180'>· {coverage}</font><br/>{reading_text}"
        if quote_lines:
            content += "<br/>" + "<br/>".join(quote_lines)
        section_rows.append(Paragraph(content, small))
    section_grid_rows = []
    for index in range(0, len(section_rows), 2):
        section_grid_rows.append([section_rows[index], section_rows[index + 1] if index + 1 < len(section_rows) else ""])
    section_table = Table(section_grid_rows, colWidths=[(page_size[0] - 24 * mm) / 2] * 2) if section_grid_rows else None
    if section_table:
        section_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.white), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#D7DEE4")), ("INNERGRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D7DEE4")), ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("VALIGN", (0, 0), (-1, -1), "TOP")]))

    quote_rows = market_report_visual_quotes(report)
    performance_rows = [row for row in quote_rows if row.get("change") is not None and row.get("quote_class") not in {"di", "treasury"} and any(section.get("key") in {"world_indices", "us_equities", "brazil_em", "crypto", "commodities"} and row in section.get("selected", []) for section in sections)]
    rate_rows = [row for row in quote_rows if row.get("change_bps") is not None and row.get("quote_class") in {"di", "treasury"}]
    performance_chart = _chart_png(performance_rows, "Variação observada (%)", "change", "%")
    rates_chart = _chart_png(rate_rows, "Movimento de juros (bps)", "change_bps", " bps")
    if section_table:
        story.extend([section_table, Spacer(1, 5)])
    chart_cells = []
    if performance_chart:
        chart_cells.append(Image(performance_chart, width=125 * mm, height=min(64 * mm, max(24 * mm, len(performance_rows) * 5.2 * mm * 125 / 95))))
    else:
        chart_cells.append(Paragraph("Variação: sem observações comparáveis com percentual.", small))
    if rates_chart:
        chart_cells.append(Image(rates_chart, width=125 * mm, height=min(58 * mm, max(22 * mm, len(rate_rows) * 5.2 * mm * 125 / 95))))
    else:
        chart_cells.append(Paragraph("Juros: sem movimentos comparáveis em pontos-base.", small))
    charts_table = Table([chart_cells], colWidths=[(page_size[0] - 24 * mm) / 2] * 2)
    charts_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.extend([charts_table, Spacer(1, 5)])

    agenda = [item for item in snapshot.get("calendar_events", []) if isinstance(item, dict)]
    story.append(Paragraph("Catalisadores e agenda", heading))
    if agenda:
        agenda_data = [["Horário (BRT)", "Evento", "Região", "Atual", "Consenso", "Anterior", "Impacto"]]
        for event in agenda[:8]:
            agenda_data.append([str(event.get("time") or "—"), replace_market_report_asset_codes(event.get("event") or "—", quote_rows), str(event.get("currency") or "—"), str(event.get("actual") or "—"), str(event.get("forecast") or "—"), str(event.get("previous") or "—"), str(event.get("impact") or "—")])
        agenda_table = Table([[Paragraph(escape(cell), small) for cell in row] for row in agenda_data], colWidths=[18 * mm, 83 * mm, 18 * mm, 25 * mm, 25 * mm, 25 * mm, 20 * mm], repeatRows=1)
        agenda_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), NAVY_LIGHT), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 1), (-1, -1), PALE), ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D7DEE4")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        story.append(agenda_table)
    else:
        story.append(Paragraph("Nenhum evento do calendário foi persistido nesta leitura.", body))

    story.extend([Spacer(1, 5), Paragraph("Narrativa operacional", heading)])
    story.extend(_markdown_blocks(market_report_public_text(report), {"body": body, "bullet": body, "h1": heading, "h2": heading, "h3": heading, "table_cell": small}))
    doc.build(story, onFirstPage=draw_chrome, onLaterPages=draw_chrome)
    return output.getvalue()
