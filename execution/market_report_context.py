"""Deterministic, freshness-aware market sections for the operational report."""

from __future__ import annotations

from datetime import datetime, time, timezone
import math
from typing import Any
from zoneinfo import ZoneInfo

from execution.market_data_engine import FRESHNESS_LIMITS_SECONDS, quote_age_seconds
from execution.market_report_sources import assess_page_snapshots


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
    state = {
        "fresh": "FRESCO",
        "last_close": "ÚLTIMO FECHAMENTO",
        "stale": "ATRASADO/REFERÊNCIA",
        "unknown": "HORÁRIO DESCONHECIDO",
    }.get(item["state"], item["state"].upper())
    return f"{item['symbol']} {item['name']}: {price_text}{move} | {state} ({_age_text(item['age_seconds'])}) | {item['source']}"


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
        return "Sem cotações dentro do limite de frescor; viés atual suspenso."
    if kind in {"rates", "fx", "commodities", "volatility"}:
        return "Leitura por instrumento; não agregar direções com unidades ou exposições diferentes."
    moves = [item["change"] for item in fresh if item["change"] is not None]
    if len(moves) < 2:
        return "Cobertura fresca insuficiente para uma leitura ampla da classe."
    threshold = 0.15 if key in {"world_indices", "us_equities", "brazil_em"} else 0.5
    positive = sum(value > threshold for value in moves)
    negative = sum(value < -threshold for value in moves)
    if positive / len(moves) >= 0.6:
        return "Predomínio positivo nas cotações frescas."
    if negative / len(moves) >= 0.6:
        return "Predomínio negativo nas cotações frescas."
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


def format_context(context: dict[str, Any]) -> str:
    lines = [
        f"REGIME GLOBAL: {context.get('regime')} | base: {context.get('regime_basis')} | score {context.get('score')} | confiança {context.get('confidence')} | cobertura determinística {context.get('coverage_pct')}%.",
        f"CURVA EUA: {context.get('curve') or {}}",
        f"RTD BRASIL: {context.get('dashboard_rtd') or {}}",
        f"CONFIRMAÇÕES: {context.get('confirmations') or []}",
        f"DIVERGÊNCIAS: {context.get('divergences') or []}",
    ]
    di = context.get("di_curve") or {}
    if di.get("available"):
        basis = "fresca" if di.get("basis") in {"fresh", "fresh_partial"} else "última observação, não ao vivo"
        points = [point for point in (di.get("front"), di.get("middle"), di.get("long")) if point]
        lines.append(
            "CURVA DI BRASIL: " + basis + " | " + di.get("shape", "") +
            f" | inclinação {((di.get('slope_pp') or 0) * 100):+.1f} bps | " +
            "; ".join(f"{point['symbol']} {point['rate']:.3f}%" for point in points) +
            f" | regime temporal: {(di.get('temporal') or {}).get('label', 'suspenso')}"
        )
    for section in context.get("sections", []):
        lines.append(
            f"\n{section['label'].upper()}: {section['reading']} "
            f"Frescas {section['fresh_count']}/{section['total']}; último fechamento {section['last_close_count']}; "
            f"atrasadas {section['stale_count']}; horário desconhecido {section['unknown_count']}."
        )
        lines.extend("- " + format_quote(item) for item in section["selected"])
        for page in section.get("page_intelligence", []):
            if page.get("status") == "not_captured":
                lines.append(f"- {page.get('page_label')}: sem captura persistida; não inferir a leitura dessa página.")
                continue
            age = page.get("age_seconds")
            age_label = _age_text(age) if age is not None else "idade desconhecida"
            page_status = str(page.get("status") or "partial").upper()
            lines.append(
                f"- PÁGINA {page.get('page_label')} [{page_status}; captura {age_label}; "
                f"dados de {page.get('data_as_of') or 'referência não informada'}; fonte {page.get('source') or 'não informada'}]: "
                f"{page.get('summary') or 'sem resumo'}"
            )
            if page.get("signals_usable"):
                lines.extend("  · " + str(signal) for signal in (page.get("signals") or [])[:5])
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

Use exclusivamente os fatos do contexto abaixo. A análise macro determinística é parte do seu contexto, não um segundo analista. Não invente dados, não trate dados atrasados como atuais, não chame regime de último fechamento de regime intradiário e não transforme inferências em ordens de compra/venda.

CONTEXTO E QUALIDADE DOS DADOS
{format_context(context)}

As capturas de páginas são saídas dos motores existentes. Integre-as sem substituir suas metodologias. Captura marcada como STALE é apenas referência anterior; NOT_CAPTURED/INSUFFICIENT/UNKNOWN_TIME não sustenta viés atual. Preserve limitações, períodos e fontes de cada motor.

CALENDÁRIO · fonte: {calendar_source}
{calendar_context}

MANCHETES RELEVANTES (contexto, não feed para reproduzir)
{news_context or 'Sem manchetes relevantes carregadas.'}

LEITURAS ANTERIORES DE HOJE
{previous_reports or 'Nenhuma leitura anterior registrada.'}

FORMATO OBRIGATÓRIO
### Panorama operacional
Regime, score/confiança determinísticos e tese central em até três bullets. A confiança da IA não pode superar a qualidade/cobertura informada.

### Leitura por mercado
Escreva exatamente um bloco para cada classe abaixo, nesta ordem:
{section_headers}
Em cada bloco, diferencie observação de interpretação: estado/direção sustentados por dados frescos; evidência concreta; implicação provável; o que acompanharia para confirmar ou invalidar. Se não houver cotação fresca suficiente, diga isso e trate dados da sessão encerrada somente como último fechamento, sem viés intradiário.

### Catalisadores e agenda
Conecte somente eventos e manchetes relevantes às classes afetadas. Informe atual, consenso e anterior quando estiverem disponíveis. Não repita manchetes sem explicar relevância.

### Síntese intermercado
Explique alinhamentos, conflitos e risco principal. Feche com um viés condicional (favorável, desfavorável ou misto) e o que o confirmaria/infirmaria. Não forneça entrada, stop, alvo ou recomendação direta.

Português do Brasil, conciso e específico. Não omita uma classe só porque ela está sem dado; marque a lacuna explicitamente.
"""


def render_local_report(context, slot_label, date_str, news, calendar_lines, calendar_source):
    sections = []
    for section in context.get("sections", []):
        evidence = "\n".join("- " + format_quote(item) for item in section["selected"])
        if not evidence:
            evidence = "- Sem instrumentos dessa classe no snapshot persistido."
        page_lines = []
        for page in section.get("page_intelligence", []):
            label = page.get("page_label", "Página")
            if page.get("status") == "not_captured":
                page_lines.append(f"- {label}: sem captura persistida; o resultado do motor não foi presumido.")
                continue
            age = _age_text(page.get("age_seconds")) if page.get("age_seconds") is not None else "idade desconhecida"
            status = str(page.get("status") or "partial").upper()
            summary = page.get("summary") or "Sem resumo disponível."
            if status == "STALE":
                summary = f"Captura antiga ({age}), somente referência anterior: {summary}"
            else:
                summary = f"{summary} (captura {age}; dados de {page.get('data_as_of') or 'data não informada'})"
            page_lines.append(f"- **{label} · {status}:** {summary}")
            if page.get("signals_usable"):
                page_lines.extend(f"  - {signal}" for signal in (page.get("signals") or [])[:4])
            elif status == "UNKNOWN_TIME":
                page_lines.append("  - Sinais direcionais suprimidos: horário da captura desconhecido.")
            elif page.get("source_status") == "insufficient":
                page_lines.append("  - O motor marcou cobertura insuficiente; sem conclusão direcional.")
            page_lines.extend(f"  - Limitação: {note}" for note in (page.get("limitations") or [])[:2])
        page_section = "\n".join(page_lines) if page_lines else "- Nenhuma captura de página vinculada a esta classe."
        sections.append(
            f"### {section['label']}\n"
            f"- **Leitura:** {section['reading']}\n"
            f"- **Cobertura:** {section['fresh_count']} frescas de {section['total']}; "
            f"{section['last_close_count']} no último fechamento; {section['stale_count']} atrasadas e {section['unknown_count']} sem horário.\n"
            f"**Motores das páginas**\n{page_section}\n"
            f"{evidence}"
        )
    headlines = [
        f"- [{item.get('source', 'Fonte')}] {item.get('title', '')}" + (f" — {item.get('summary', '')}" if item.get("summary") else "")
        for item in (news or [])[:4] if item.get("title")
    ] or ["- Sem manchetes recentes carregadas; não foi inferida narrativa de notícia ausente."]
    macro = (
        f"{context.get('regime', 'Dados insuficientes')} · {context.get('regime_basis', 'base não classificada')} · "
        f"score {context.get('score', '—')} · "
        f"confiança {context.get('confidence', 'Baixa')} · cobertura {context.get('coverage_pct', 0)}%."
    )
    confirmations = context.get("confirmations") or ["Sem confirmação ampla entre blocos frescos."]
    divergences = context.get("divergences") or ["Sem divergência mensurável na amostra válida."]
    return f"""### Panorama operacional
Leitura {slot_label} · {date_str}. {macro}

### Leitura por mercado
{chr(10).join(sections)}

### Catalisadores e agenda
- **Fonte do calendário:** {calendar_source}.
{chr(10).join(calendar_lines)}
{chr(10).join(headlines)}

### Síntese intermercado
- **Confirmações:** {"; ".join(confirmations[:4])}
- **Divergências e riscos:** {"; ".join(divergences[:4])}
- **Uso:** contexto de mercado condicionado ao frescor e à cobertura; não é ordem de compra ou venda. Sem cotação fresca em uma classe, o viés dela fica suspenso.
"""
