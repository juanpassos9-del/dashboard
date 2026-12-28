"""Deterministic, freshness-aware market sections for the operational report."""

from __future__ import annotations

from datetime import datetime, time, timezone
import math
from typing import Any
from zoneinfo import ZoneInfo

from execution.market_data_engine import FRESHNESS_LIMITS_SECONDS, quote_age_seconds
from execution.market_report_sources import (
    assess_page_snapshots,
    market_report_asset_name,
    replace_market_report_asset_codes,
)


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _categories(global_data: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(global_data, dict):
        return {}
    categories = global_data.get("categories", global_data)
    return categories if isinstance(categories, dict) else {}


def _category_rows(global_data: Any, *tokens: str) -> list[tuple[str, dict[str, Any]]]:
    tokens = tuple(token.upper() for token in tokens)
    return [
        (str(category), item)
        for category, rows in _categories(global_data).items()
        if isinstance(rows, list) and any(token in str(category).upper() for token in tokens)
        for item in rows if isinstance(item, dict)
    ]


def _symbol(item: dict[str, Any]) -> str:
    return str(item.get("symbol") or item.get("ticker") or "").strip().upper()


def _is_brazil_index(item: dict[str, Any]) -> bool:
    return _symbol(item) in {"^BVSP", "IBOV", "IBOVESPA"} or "BOVESPA" in str(item.get("name") or "").upper()


def _is_volatility(item: dict[str, Any]) -> bool:
    symbol = _symbol(item)
    name = str(item.get("name") or "").upper()
    return (
        str(item.get("quote_class") or "").lower() == "volatility"
        or symbol in {"^VIX", "^VXN", "^GVZ", "^OVX", "^VXEWZ", "DVOL"}
        or "VOLATIL" in name
        or name == "VIX"
    )


def _is_crypto(item: dict[str, Any]) -> bool:
    symbol = _symbol(item)
    text = f"{item.get('name') or ''} {symbol}".upper()
    return (
        str(item.get("quote_class") or "").lower() == "crypto"
        or symbol.endswith(("-USD", "USDT"))
        or any(term in text for term in ("BITCOIN", "ETHEREUM", "SOLANA", "BTC", "ETH", "SOL"))
    )


def _is_commodity(item: dict[str, Any]) -> bool:
    symbol = _symbol(item)
    text = f"{item.get('name') or ''} {symbol}".upper()
    return (
        str(item.get("quote_class") or "").lower() == "commodity"
        or any(term in text for term in (
            "BRENT", "WTI", "OIL", "CRUDE", "GOLD", "OURO", "SILVER", "PRATA",
            "COPPER", "COBRE", "NATURAL GAS", "NG=F", "HG=F", "GC=F", "SI=F", "PL=F", "PA=F",
        ))
    )


def _dedupe(rows: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    result = {}
    for category, item in rows:
        key = _symbol(item) or f"{category}:{item.get('name', '')}"
        result.setdefault(key, (category, item))
    return list(result.values())


def _quote_class(category: str, item: dict[str, Any]) -> str:
    value = str(item.get("quote_class") or "").lower()
    if value in FRESHNESS_LIMITS_SECONDS:
        return value
    category = category.upper()
    if "DI FUTURO" in category:
        return "di"
    if "TREASUR" in category or "YIELD" in category:
        return "treasury"
    if "MOEDAS" in category or "FOREX" in category:
        return "fx"
    if _is_crypto(item):
        return "crypto"
    if _is_commodity(item):
        return "commodity"
    if "ÍNDICE" in category or "INDICE" in category or "ETF" in category or "BRASIL" in category:
        return "equity"
    return "other"


def _session_is_open(session: str, now: datetime) -> bool:
    from execution.ai_analyst import _session_open

    if session in {"us_equity", "br_equity", "treasury", "commodity", "fx", "crypto"}:
        return _session_open(now, session)
    if session == "tokyo":
        local = now.astimezone(ZoneInfo("Asia/Tokyo"))
        return local.weekday() < 5 and time(9, 0) <= local.time() < time(15, 0)
    if session == "europe":
        local = now.astimezone(ZoneInfo("Europe/Berlin"))
        return local.weekday() < 5 and time(9, 0) <= local.time() < time(17, 30)
    if session == "london":
        local = now.astimezone(ZoneInfo("Europe/London"))
        return local.weekday() < 5 and time(8, 0) <= local.time() < time(16, 30)
    return True


def _report_session(key: str, item: dict[str, Any]) -> str:
    symbol = _symbol(item)
    if key == "crypto" or (key == "volatility" and symbol == "DVOL"):
        return "crypto"
    if key == "fx":
        return "fx"
    if key == "us_rates":
        return "treasury"
    if key == "br_di":
        return "br_equity"
    if key == "commodities":
        return "commodity"
    if key == "brazil_em" and _is_brazil_index(item):
        return "br_equity"
    if key == "world_indices":
        if symbol == "^N225":
            return "tokyo"
        if symbol in {"^STOXX50E", "^GDAXI"}:
            return "europe"
        if symbol == "^FTSE":
            return "london"
    return "us_equity"


def _quote_view(category: str, item: dict[str, Any], now: datetime, section_key: str) -> dict[str, Any]:
    quote_class = _quote_class(category, item)
    age = quote_age_seconds(item, now=now)
    try:
        limit = float(item.get("max_age_seconds") or FRESHNESS_LIMITS_SECONDS[quote_class])
    except (TypeError, ValueError, OverflowError):
        limit = float(FRESHNESS_LIMITS_SECONDS[quote_class])
    session = _report_session(section_key, item)
    if age is None:
        state = "unknown"
    elif age <= limit:
        state = "fresh"
    elif not _session_is_open(session, now) and age <= (48 if session == "fx" else 72) * 60 * 60:
        state = "last_close"
    else:
        state = "stale"
    return {
        "symbol": _symbol(item) or "—",
        "name": str(item.get("name") or item.get("symbol") or "Ativo"),
        "price": _number(item.get("price")),
        "change": _number(item.get("change_percent", item.get("change"))),
        "change_bps": _number(item.get("change_bps")),
        "quote_class": quote_class,
        "state": state,
        "age_seconds": age,
        "source": str(item.get("source") or "fonte não informada"),
        "source_timestamp": item.get("source_timestamp"),
    }


def _age_text(seconds: float | None) -> str:
    if seconds is None:
        return "horário desconhecido"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}min"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def format_quote(item: dict[str, Any]) -> str:
    name = market_report_asset_name(item)
    price = item.get("price")
    if price is None:
        price_text = "preço indisponível"
    elif item.get("quote_class") in {"di", "treasury"}:
        price_text = f"taxa {price:.3f}%"
    else:
        price_text = f"{price:,.4f}" if abs(price) < 10 else f"{price:,.2f}"

    if item.get("quote_class") in {"di", "treasury"}:
        move = f"; {item['change_bps']:+.1f} bps" if item.get("change_bps") is not None else ""
    else:
        move = f"; {item['change']:+.2f}%" if item.get("change") is not None else ""
    qualifier = {
        "last_close": " · último fechamento",
        "stale": " · referência anterior",
        "unknown": " · horário não informado",
    }.get(item.get("state"), "")
    return f"{name}: {price_text}{move}{qualifier}"


def _section_specs(global_data: Any):
    indices = _category_rows(global_data, "ÍNDICES", "INDICES")
    emerging = _category_rows(global_data, "EMERGENTES", "BRASIL")
    mixed = _category_rows(global_data, "COMMODITIES")
    volatility = _category_rows(global_data, "VOLATILIDADE")
    index_volatility = [(category, item) for category, item in indices if _is_volatility(item)]
    return [
        ("world_indices", "Índices globais", [(category, item) for category, item in indices if not _is_brazil_index(item) and not _is_volatility(item)], "indices"),
        ("us_equities", "Ações EUA e ETFs setoriais", _category_rows(global_data, "ETFS SETORIAIS", "SETORES", "STOCKS"), "equities"),
        ("us_rates", "Juros dos EUA", _category_rows(global_data, "TREASURIES", "YIELDS"), "rates"),
        ("br_di", "Curva DI Brasil", _category_rows(global_data, "DI FUTURO"), "rates"),
        ("fx", "Dólar e FX", _category_rows(global_data, "MOEDAS", "FOREX"), "fx"),
        ("brazil_em", "Brasil e emergentes", emerging + [(category, item) for category, item in indices if _is_brazil_index(item)], "equities"),
        ("commodities", "Commodities", [(category, item) for category, item in mixed if _is_commodity(item)], "commodities"),
        ("crypto", "Cripto", [(category, item) for category, item in mixed if _is_crypto(item)], "crypto"),
        ("volatility", "Volatilidade", volatility or index_volatility, "volatility"),
    ]


def _section_reading(key: str, kind: str, fresh: list[dict[str, Any]]) -> str:
    if not fresh:
        return "Sem observações atuais suficientes; viés direcional suspenso."
    if kind in {"rates", "fx", "commodities", "volatility"}:
        return "Leitura por instrumento; não agregar direções com unidades ou exposições diferentes."
    moves = [item["change"] for item in fresh if item["change"] is not None]
    if len(moves) < 2:
        return "Poucas observações comparáveis para uma leitura ampla da classe."
    threshold = 0.15 if key in {"world_indices", "us_equities", "brazil_em"} else 0.5
    positive = sum(value > threshold for value in moves)
    negative = sum(value < -threshold for value in moves)
    if positive / len(moves) >= 0.6:
        return "Predomínio positivo entre os ativos observados."
    if negative / len(moves) >= 0.6:
        return "Predomínio negativo entre os ativos observados."
    return "Movimento misto, sem maioria direcional clara."


def _build_sections(global_data: Any, now: datetime) -> list[dict[str, Any]]:
    output = []
    for key, label, rows, kind in _section_specs(global_data):
        observations = [_quote_view(category, item, now, key) for category, item in _dedupe(rows)]
        fresh = [item for item in observations if item["state"] == "fresh"]
        last_close = [item for item in observations if item["state"] == "last_close"]
        stale = sorted((item for item in observations if item["state"] == "stale"), key=lambda item: item["age_seconds"] or 0)
        unknown = [item for item in observations if item["state"] == "unknown"]
        ranked = sorted(fresh, key=lambda item: abs(item["change"] or 0), reverse=True)
        selected = ranked[:6] if fresh else last_close[:4] + stale[:2] + unknown[:1]
        output.append({
            "key": key,
            "label": label,
            "kind": kind,
            "total": len(observations),
            "fresh_count": len(fresh),
            "last_close_count": len(last_close),
            "stale_count": len(stale),
            "unknown_count": len(unknown),
            "reading": _section_reading(key, kind, fresh),
            "selected": selected,
        })
    return output


def build_operational_context(
    local_data: Any,
    global_data: Any,
    calendar_events: Any,
    now: datetime | None = None,
    page_intelligence: Any = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    try:
        from execution.ai_analyst import build_macro_regime_context

        macro = build_macro_regime_context(local_data, global_data, calendar_events, now=now)
    except Exception as error:
        print(f"[WARN] Contexto determinístico do Market Report indisponível: {error}")
        macro = {
            "regime": "Dados insuficientes", "confidence": "Baixa", "score": None,
            "data_quality": {"coverage_pct": 0}, "curve": {}, "block_scores": {},
            "confirmations": [], "divergences": [], "dashboard_rtd": {},
        }

    try:
        from execution.di_curve import extract_di_contracts
        from execution.di_market_intelligence import analyze_di_curve_intelligence

        di_curve = analyze_di_curve_intelligence(extract_di_contracts(global_data, now=now), now=now)
    except Exception as error:
        print(f"[WARN] Curva DI indisponível no contexto do Market Report: {error}")
        di_curve = {"available": False}

    sections = _build_sections(global_data, now)
    page_snapshots = assess_page_snapshots(page_intelligence, now=now)
    for section in sections:
        section["page_intelligence"] = [
            page for page in page_snapshots
            if section["key"] in (page.get("asset_classes") or [])
        ]
    core_sections = [
        section for section in sections
        if section["key"] in {"world_indices", "us_equities", "us_rates", "fx", "brazil_em"}
    ]
    core_fresh = sum(section["fresh_count"] for section in core_sections)
    core_total = sum(section["total"] for section in core_sections)
    quote_fresh = sum(section["fresh_count"] for section in sections)
    quote_total = sum(section["total"] for section in sections)
    captured_pages = [page for page in page_snapshots if page.get("status") != "not_captured"]
    usable_pages = [page for page in page_snapshots if page.get("signals_usable")]
    fresh_pages = [page for page in usable_pages if page.get("status") == "available"]
    if not core_total:
        regime_basis = "sem cobertura suficiente de mercados tradicionais"
    elif core_fresh == 0:
        regime_basis = "referência de último fechamento; sem regime intradiário confirmado"
    elif core_fresh < core_total:
        regime_basis = "base mista; conferir frescor por classe"
    else:
        regime_basis = "cotações frescas nas classes tradicionais"

    metadata = global_data.get("metadata", {}) if isinstance(global_data, dict) else {}
    return {
        "regime": macro.get("regime", "Dados insuficientes"),
        "regime_basis": regime_basis,
        "core_fresh_count": core_fresh,
        "core_total_count": core_total,
        "score": macro.get("score"),
        "confidence": macro.get("confidence", "Baixa"),
        "coverage_pct": (macro.get("data_quality") or {}).get("coverage_pct", 0),
        "quote_fresh_count": quote_fresh,
        "quote_total_count": quote_total,
        "quote_coverage_pct": round(100 * quote_fresh / quote_total, 1) if quote_total else 0,
        "sections_with_fresh_quotes": sum(section["fresh_count"] > 0 for section in sections),
        "sections_total": len(sections),
        "page_fresh_count": len(fresh_pages),
        "page_usable_count": len(usable_pages),
        "page_captured_count": len(captured_pages),
        "page_total_count": len(page_snapshots),
        "data_quality": macro.get("data_quality", {}),
        "block_scores": macro.get("block_scores", {}),
        "confirmations": macro.get("confirmations", []),
        "divergences": macro.get("divergences", []),
        "curve": macro.get("curve", {}),
        "di_curve": di_curve,
        "dashboard_rtd": macro.get("dashboard_rtd", {}),
        "market_snapshot_timestamp": metadata.get("generated_at_utc") or metadata.get("full_timestamp"),
        "sections": sections,
        "page_intelligence": page_snapshots,
    }


def build_visual_snapshot(context: dict[str, Any], calendar_events: Any) -> dict[str, Any]:
    """Persist the exact market and calendar observations used by one report."""
    def json_value(value: Any) -> Any:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if hasattr(value, "item"):
            try:
                return json_value(value.item())
            except (TypeError, ValueError):
                pass
        if hasattr(value, "isoformat"):
            try:
                return value.isoformat()
            except (TypeError, ValueError):
                pass
        return str(value)

    fields = ("symbol", "name", "price", "change", "change_bps", "quote_class", "state", "age_seconds", "source", "source_timestamp")
    sections = []
    for section in context.get("sections", []):
        if not isinstance(section, dict):
            continue
        selected = []
        for quote in section.get("selected", []):
            if not isinstance(quote, dict):
                continue
            selected.append({key: json_value(quote.get(key)) for key in fields})
        sections.append({
            "key": section.get("key"),
            "label": section.get("label"),
            "kind": section.get("kind"),
            "total": section.get("total", 0),
            "fresh_count": section.get("fresh_count", 0),
            "reading": section.get("reading", ""),
            "selected": selected,
        })
    event_fields = ("date", "time", "currency", "event", "impact", "actual", "forecast", "previous")
    events = []
    for event in calendar_events if isinstance(calendar_events, list) else []:
        if isinstance(event, dict):
            events.append({key: json_value(event.get(key)) for key in event_fields})
    return {"version": 1, "sections": sections, "calendar_events": events}


def format_context(context: dict[str, Any]) -> str:
    report_quotes = [
        quote
        for section in context.get("sections", [])
        for quote in section.get("selected", [])
        if isinstance(quote, dict)
    ]
    lines = [
        f"REGIME GLOBAL: {context.get('regime')} | base: {context.get('regime_basis')} | score {context.get('score')} | confiança {context.get('confidence')}.",
        f"COBERTURA: motor macro {context.get('coverage_pct', 0)}%; ativos com variação comparável {context.get('quote_fresh_count', 0)}/{context.get('quote_total_count', 0)} ({context.get('quote_coverage_pct', 0)}%); classes cobertas {context.get('sections_with_fresh_quotes', 0)}/{context.get('sections_total', 0)}; páginas/motores utilizáveis {context.get('page_usable_count', 0)}/{context.get('page_total_count', 0)}.",
        "CURVA EUA: " + replace_market_report_asset_codes(context.get("curve") or {}, report_quotes),
        "RTD BRASIL: " + replace_market_report_asset_codes(context.get("dashboard_rtd") or {}, report_quotes),
        "CONFIRMAÇÕES: " + replace_market_report_asset_codes(context.get("confirmations") or [], report_quotes),
        "DIVERGÊNCIAS: " + replace_market_report_asset_codes(context.get("divergences") or [], report_quotes),
    ]
    summary_page = next(
        (page for page in context.get("page_intelligence", []) if page.get("page_id") == "summary"),
        None,
    )
    if summary_page and summary_page.get("signals_usable"):
        lines.append(
            "\nLEITURA CONSOLIDADA DA PÁGINA RESUMO: "
            + replace_market_report_asset_codes(summary_page.get("summary") or "sem síntese", report_quotes)
        )
        lines.extend(
            "- " + replace_market_report_asset_codes(signal, report_quotes)
            for signal in (summary_page.get("signals") or [])[:8]
        )
        lines.extend(
            "- Cenário do calendário · " + replace_market_report_asset_codes(item, report_quotes)
            for item in (summary_page.get("calendar_scenarios") or [])[:2]
        )
        lines.extend("- Limitação da Resumo: " + str(note) for note in (summary_page.get("limitations") or [])[:2])
    elif summary_page and summary_page.get("status") not in {"not_captured", "insufficient"}:
        lines.append("\nLEITURA DA PÁGINA RESUMO: captura anterior ou sem horário validável; não sustenta leitura atual.")
    di = context.get("di_curve") or {}
    if di.get("available"):
        points = [point for point in (di.get("front"), di.get("middle"), di.get("long")) if point]
        lines.append(
            "CURVA DI BRASIL: " + di.get("shape", "") +
            f" | inclinação {((di.get('slope_pp') or 0) * 100):+.1f} bps | " +
            "; ".join(f"{market_report_asset_name(point)} {point['rate']:.3f}%" for point in points) +
            f" | regime temporal: {(di.get('temporal') or {}).get('label', 'suspenso')}"
        )
    for section in context.get("sections", []):
        lines.append(f"\n{section['label'].upper()}: {section['reading']}")
        lines.extend("- " + format_quote(item) for item in section["selected"])
        for page in section.get("page_intelligence", []):
            if page.get("page_id") == "summary":
                continue
            if page.get("status") == "not_captured":
                continue
            page_status = str(page.get("status") or "partial").upper()
            page_summary = replace_market_report_asset_codes(page.get("summary") or "sem resumo", report_quotes)
            lines.append(f"- PÁGINA {page.get('page_label')} [{page_status}]: {page_summary}")
            if page.get("signals_usable"):
                lines.extend(
                    "  · " + replace_market_report_asset_codes(signal, report_quotes)
                    for signal in (page.get("signals") or [])[:5]
                )
            elif page.get("status") == "unknown_time":
                lines.append("  · Sinais suprimidos: horário da captura desconhecido.")
            elif page.get("source_status") == "insufficient":
                lines.append("  · Sinais suprimidos: o motor marcou cobertura insuficiente.")
            lines.extend("  · Limitação: " + str(note) for note in (page.get("limitations") or [])[:3])
        if not section["total"]:
            lines.append("- Sem instrumentos dessa classe no snapshot persistido.")
    return "\n".join(lines)


def build_prompt(context, slot_label, date_str, news_context, calendar_context, calendar_source, previous_reports):
    section_headers = "\n".join(f"### {section['label']}" for section in context.get("sections", []))
    return f"""Você é o único analista responsável pelo Market Report operacional de {date_str} — leitura {slot_label}.

Use exclusivamente os fatos do contexto abaixo. A análise macro determinística é parte do seu contexto, não um segundo analista. Não invente dados, não trate referências anteriores como cotações atuais, não chame regime de último fechamento de regime intradiário e não transforme inferências em ordens de compra/venda.
Escreva como uma única narrativa de mesa: apresente a tese, percorra os mercados em sequência e explique como cada classe pode transmitir ou confirmar pressão na seguinte. Só chame uma relação de confirmação quando os dados sustentarem os dois lados; caso contrário, descreva-a como mecanismo a acompanhar. Não use frases genéricas como “o mercado tende a precificar” sem evidência específica. Diferencie cobertura do motor macro, cobertura das cotações e cobertura das páginas.
Na redação, use apenas o nome legível do ativo e sua classe quando útil (por exemplo, “índice KOSPI”, “Petrobras”, “Treasury de 10 anos”). Nunca exponha ticker, código de contrato, símbolo de bolsa, corretora ou provedor das cotações. Não liste fontes técnicas; use proveniência apenas internamente.

CONTEXTO E QUALIDADE DOS DADOS
{format_context(context)}

As capturas de páginas são saídas dos motores existentes. Integre-as sem substituir suas metodologias. Captura marcada como STALE é apenas referência anterior; NOT_CAPTURED/INSUFFICIENT/UNKNOWN_TIME não sustenta viés atual. Preserve limitações e períodos dos motores, sem citar nomes de provedores.

CALENDÁRIO ECONÔMICO
{calendar_context}

MANCHETES RELEVANTES (contexto, não feed para reproduzir)
{news_context or 'Sem manchetes relevantes carregadas.'}

LEITURAS ANTERIORES DE HOJE
{previous_reports or 'Nenhuma leitura anterior registrada.'}

FORMATO OBRIGATÓRIO
### Panorama operacional
Abra com uma tese de 2 a 4 frases, ligando regime determinístico, evidência fresca e limites da amostra. Nomeie separadamente cobertura do motor macro, das cotações e das páginas; não interprete falta de cobertura como neutralidade. A confiança do texto não pode superar a qualidade/cobertura informada.

### Leitura por mercado
Escreva exatamente um bloco para cada classe abaixo, nesta ordem:
{section_headers}
Em cada bloco, use prosa curta e conectada (não uma lista de campos): dado observado -> leitura -> elo possível com a próxima classe -> confirmação que falta. Cite 1 a 3 evidências concretas. Se não houver cotação fresca suficiente, suspenda o viés e rotule referências anteriores; não repita páginas sem captura em cada classe.

### Catalisadores e agenda
Conecte somente eventos e manchetes relevantes às classes afetadas. Informe atual, consenso e anterior quando estiverem disponíveis. Não repita manchetes sem explicar relevância.

### Síntese intermercado
Feche a narrativa conectando as evidências observadas na ordem juros/dólar -> índices -> commodities -> Brasil -> cripto, pulando elos indisponíveis sem inventar. Explique alinhamentos e conflitos, indique o risco principal e finalize com viés condicional e o que o confirmaria/infirmaria. Não forneça entrada, stop, alvo ou recomendação direta.

Português do Brasil, conciso e específico. Não omita uma classe só porque ela está sem dado; marque a lacuna explicitamente.
"""


def render_local_report(context, slot_label, date_str, news, calendar_lines, calendar_source):
    sections_by_key = {section["key"]: section for section in context.get("sections", [])}
    report_quotes = [
        quote
        for section in context.get("sections", [])
        for quote in section.get("selected", [])
        if isinstance(quote, dict)
    ]
    quote_coverage = (
        f"{context.get('quote_fresh_count', 0)}/{context.get('quote_total_count', 0)} ativos com variação comparável "
        f"({context.get('quote_coverage_pct', 0)}%)"
    )
    if context.get("score") is None or context.get("regime") == "Dados insuficientes":
        thesis = (
            "Os dados disponíveis ainda não sustentam um regime macro consolidado. "
            "A leitura abaixo organiza evidências por classe, mas não transforma lacunas de cobertura em sinal neutro."
        )
    else:
        thesis = (
            f"O motor determinístico classifica o quadro como **{context.get('regime')}** "
            f"(score {context.get('score')}, confiança {context.get('confidence', 'Baixa')}). "
            f"Essa é uma hipótese condicionada: {context.get('regime_basis', 'base não classificada')}."
        )
    thesis += (
        f" Cobertura do motor macro: {context.get('coverage_pct', 0)}%; {quote_coverage}; "
        f"{context.get('page_usable_count', 0)}/{context.get('page_total_count', 0)} motores de página com sinal utilizável."
    )
    summary_page = next(
        (page for page in context.get("page_intelligence", []) if page.get("page_id") == "summary"),
        None,
    )
    if summary_page and summary_page.get("signals_usable"):
        summary_signals = "; ".join(
            replace_market_report_asset_codes(item, report_quotes)
            for item in (summary_page.get("signals") or [])[:4]
        )
        calendar_scenarios = "; ".join(
            replace_market_report_asset_codes(item, report_quotes)
            for item in (summary_page.get("calendar_scenarios") or [])[:2]
        )
        thesis += (
            " Leitura integrada da página Resumo: "
            + replace_market_report_asset_codes(summary_page.get("summary") or "síntese indisponível", report_quotes)
            + (f" Evidências: {summary_signals}." if summary_signals else "")
            + (f" Cenário pré e pós-evento: {calendar_scenarios}." if calendar_scenarios else "")
        )

    market_blocks = []
    for section in context.get("sections", []):
        fresh = [item for item in section.get("selected", []) if item.get("state") == "fresh"]
        prior = [item for item in section.get("selected", []) if item.get("state") != "fresh"]
        if fresh:
            evidence = "; ".join(format_quote(item) for item in fresh[:3])
            opening = section["reading"]
            if section.get("kind") in {"rates", "fx", "commodities", "volatility"}:
                opening = _instrument_reading(section, fresh)
            paragraph = f"{opening}. Evidência: {evidence}."
        elif prior:
            evidence = "; ".join(format_quote(item) for item in prior[:2])
            paragraph = f"Sem observações atuais suficientes para confirmação intradiária. Referências anteriores: {evidence}."
        elif section.get("total"):
            paragraph = "A classe tem ativos cadastrados, mas nenhum timestamp válido para sustentar uma leitura atual."
        else:
            paragraph = "Não há instrumentos desta classe no snapshot utilizado."

        page_notes = []
        for page in section.get("page_intelligence", []):
            if page.get("page_id") == "summary":
                continue
            if page.get("status") == "not_captured":
                continue
            summary = str(page.get("summary") or "Leitura sem resumo.")
            if page.get("status") == "stale":
                page_notes.append(
                    f"{page.get('page_label')} é somente referência anterior: "
                    f"{replace_market_report_asset_codes(summary, report_quotes)}."
                )
            elif page.get("signals_usable"):
                signals = "; ".join(
                    replace_market_report_asset_codes(item, report_quotes)
                    for item in (page.get("signals") or [])[:2]
                )
                page_notes.append(
                    f"{page.get('page_label')}: {replace_market_report_asset_codes(summary, report_quotes)}"
                    + (f" Evidências do motor: {signals}." if signals else "")
                )
            elif page.get("status") == "unknown_time":
                page_notes.append(f"{page.get('page_label')}: horário da captura desconhecido; sinais direcionais suprimidos.")
            elif page.get("source_status") == "insufficient":
                page_notes.append(f"{page.get('page_label')}: cobertura insuficiente, sem conclusão direcional.")
            if len(page_notes) >= 2:
                break
        if page_notes:
            paragraph += " " + " ".join(page_notes)
        market_blocks.append(f"### {section['label']}\n{paragraph}")

    intermarket = _intermarket_narrative(sections_by_key)
    confirmations = [replace_market_report_asset_codes(item, report_quotes) for item in context.get("confirmations") or []]
    divergences = [replace_market_report_asset_codes(item, report_quotes) for item in context.get("divergences") or []]
    if confirmations:
        intermarket += " O motor macro registra como confirmações: " + "; ".join(confirmations[:3]) + "."
    if divergences:
        intermarket += " O principal conflito observado é: " + "; ".join(divergences[:3]) + "."
    if not intermarket:
        intermarket = "Sem conjunto de classes frescas suficiente para montar um encadeamento intermercado; a leitura permanece por instrumento."

    agenda = "\n".join(str(line) for line in (calendar_lines or [])) or "- Sem eventos do calendário carregados para esta leitura."
    headlines = _relevant_headlines(news)
    news_text = "\n".join(headlines) if headlines else "Sem manchetes recentes com vínculo claro aos mercados acompanhados; nenhuma relação foi inferida."
    return f"""### Panorama operacional
Leitura {slot_label} · {date_str}. {thesis}

### Leitura por mercado
{chr(10).join(market_blocks)}

### Catalisadores e agenda
Eventos e manchetes são contexto; só são tratados como reação observada quando há comparação de preço antes/depois.
{agenda}

{news_text}

### Síntese intermercado
{intermarket}

O relatório organiza evidências, não fornece ordem de compra ou venda. Classes sem cotação fresca permanecem sem viés intradiário.
"""


def _instrument_reading(section, quotes):
    if section.get("kind") in {"fx", "commodities", "volatility"}:
        movements = []
        for item in quotes[:3]:
            move = item.get("change")
            if move is not None:
                movements.append(f"{market_report_asset_name(item)} {move:+.2f}%")
        if movements:
            return "Leitura por instrumento, sem somar exposições diferentes: " + ", ".join(movements)
        return "Há cotações frescas, mas sem variação comparável para interpretar"
    if section.get("kind") == "rates":
        moves = [item.get("change_bps") for item in quotes if item.get("change_bps") is not None]
        threshold = 0.5
    else:
        moves = [item.get("change") for item in quotes if item.get("change") is not None]
        threshold = 0.05
    up = sum(value > threshold for value in moves)
    down = sum(value < -threshold for value in moves)
    if not moves:
        return "Há cotações frescas, mas a variação não está disponível para interpretar a direção"
    if up and down:
        label = "taxas" if section.get("kind") == "rates" else "instrumentos"
        return f"Movimento divergente entre {label}: {up} subiram e {down} recuaram"
    if up:
        return f"Alta em {len(moves)} taxas frescas, medida em pontos-base"
    if down:
        return f"Queda em {len(moves)} taxas frescas, medida em pontos-base"
    return f"Variações próximas da estabilidade em {len(moves)} taxas frescas"


def _intermarket_narrative(sections):
    fresh = lambda section: [item for item in section.get("selected", []) if item.get("state") == "fresh"]
    ordered = [
        ("us_rates", "A leitura começa pelos juros americanos"),
        ("fx", "O dólar/FX é o próximo filtro"),
        ("world_indices", "Em seguida, os índices mostram se o apetite por risco acompanha ou diverge desse pano de fundo"),
        ("commodities", "Commodities funcionam como uma checagem paralela de inflação e demanda, sem serem agregadas numa única direção"),
        ("brazil_em", "No Brasil e emergentes, a pergunta é se a resposta local confirma ou se afasta do exterior"),
        ("crypto", "Por fim, cripto oferece uma leitura contínua de risco, mas pode divergir dos mercados tradicionais"),
    ]
    parts = []
    for key, transition in ordered:
        section = sections.get(key, {})
        quotes = fresh(section)
        if not quotes:
            continue
        reading = _instrument_reading(section, quotes) if section.get("kind") in {"rates", "fx", "commodities", "volatility"} else section.get("reading")
        parts.append(f"{transition}: {reading}.")
    if len(parts) >= 2:
        return " ".join(parts) + " Essas relações são caminhos de transmissão a monitorar; co-movimento, por si só, não prova causalidade."
    return " ".join(parts)


def _relevant_headlines(news):
    if not news:
        return []
    keywords = {
        "juros e dólar": ("fed", "fomc", "powell", "rate", "yield", "treasury", "dollar", "dxy", "juros"),
        "índices e tecnologia": ("nasdaq", "s&p", "stocks", "equities", "nvidia", "technology", "tech", "ações"),
        "energia e inflação": ("oil", "brent", "wti", "energy", "eia", "petróleo", "inflação"),
        "Brasil e emergentes": ("brazil", "brasil", "ibovespa", "ewz", "real", "banco central"),
        "cripto": ("bitcoin", "ethereum", "crypto", "cripto", "btc", "eth"),
    }
    output = []
    for item in news:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        body = f"{title} {item.get('summary') or ''}".casefold()
        tags = [label for label, terms in keywords.items() if any(term in body for term in terms)]
        context = ", ".join(tags) if tags else "tema macro sem vínculo de ativo identificado"
        summary = " ".join(str(item.get("summary") or "").split())
        if len(summary) > 220:
            summary = summary[:217].rsplit(" ", 1)[0] + "..."
        output.append(f"- **{title}**" + (f" — {summary}" if summary else "") + f" (contexto: {item.get('source', 'fonte não informada')}; relação possível com {context}).")
        if len(output) == 4:
            break
    return output
