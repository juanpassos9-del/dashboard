"""Export selected operational Market Reports without fetching new data."""

from __future__ import annotations

from datetime import datetime
from html import escape
from io import BytesIO
import re
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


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


def build_market_report_markdown(report: dict[str, Any]) -> str:
    """Return a portable Markdown copy with metadata from the selected report."""
    lines = [
        "# Market Report · Relatório operacional",
        "",
        f"- **Leitura:** {_display(report.get('slot_label', report.get('slot')))}",
        f"- **Data:** {_display(report.get('date'))}",
        f"- **Atualizado em:** {_display(report.get('updated_at'))}",
        f"- **Redação:** {_display(report.get('provider'))}",
        f"- **Regime global:** {_display(report.get('macro_regime'))}",
        f"- **Score macro:** {_display(report.get('macro_score'))}",
        f"- **Confiança:** {_display(report.get('confidence'))}",
        f"- **Cobertura macro:** {_display(report.get('coverage_pct'))}%" if report.get("coverage_pct") is not None else "- **Cobertura macro:** —",
        f"- **Calendário:** {_display(report.get('calendar_source'))}",
        "",
        "---",
        "",
        str(report.get("report") or "Relatório sem conteúdo."),
        "",
        "---",
        "Exportado do TTS Dashboard. Leitura informativa baseada nos dados registrados nesta execução.",
    ]
    return "\n".join(lines)


def market_report_filename(report: dict[str, Any], extension: str) -> str:
    date = re.sub(r"[^0-9-]", "", str(report.get("date") or "relatorio")) or "relatorio"
    slot = re.sub(r"[^a-zA-Z0-9_-]", "-", str(report.get("slot") or "leitura")).strip("-") or "leitura"
    return f"market-report-{date}-{slot}.{extension.lstrip('.')}"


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
    story.append(Paragraph(f"Atualizado em {escape(updated)} · Redação: {escape(_display(report.get('provider')))}", ParagraphStyle("ReportMeta", parent=styles["body"], fontSize=8, textColor=MUTED, spaceAfter=10)))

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
        f"Cotações frescas: {report.get('quote_fresh_count', '—')}/{report.get('quote_total_count', '—')}",
        f"Motores de página utilizáveis: {report.get('page_usable_count', '—')}/{report.get('page_total_count', '—')}",
        f"Calendário: {_display(report.get('calendar_source'))}",
    ]
    if quality:
        details.append(f"Cotações atrasadas: {len(quality.get('stale_assets') or [])}")
    story.append(Paragraph(escape("  ·  ".join(details)), ParagraphStyle("ReportDetails", parent=styles["body"], fontSize=7.5, textColor=MUTED, spaceAfter=7)))
    story.append(HRFlowable(width="100%", thickness=1, color=GOLD, spaceBefore=2, spaceAfter=7))
    story.extend(_markdown_blocks(str(report.get("report") or "Relatório sem conteúdo."), styles))
    doc.build(story, onFirstPage=draw_chrome, onLaterPages=draw_chrome)
    return output.getvalue()
