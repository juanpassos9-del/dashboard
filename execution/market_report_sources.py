"""Compact snapshots of existing dashboard-page intelligence for Market Report."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
from zoneinfo import ZoneInfo


_REPORT_ASSET_LABELS = {
    "^GSPC": "índice S&P 500", "SPX": "índice S&P 500", "US500": "índice S&P 500",
    "^IXIC": "índice Nasdaq Composite", "^NDX": "índice Nasdaq 100", "NDX": "índice Nasdaq 100", "US100": "índice Nasdaq 100",
    "^DJI": "índice Dow Jones", "US30": "índice Dow Jones", "^RUT": "índice Russell 2000",
    "^KS11": "índice KOSPI", "KS11": "índice KOSPI", "KOSPI": "índice KOSPI", "COSPI": "índice KOSPI",
    "^N225": "índice Nikkei 225", "^GDAXI": "índice DAX", "^FTSE": "índice FTSE 100",
    "^STOXX50E": "índice EURO STOXX 50", "^BVSP": "índice Ibovespa", "IBOV": "índice Ibovespa", "IBOVESPA": "índice Ibovespa",
    "AAPL": "Apple", "MSFT": "Microsoft", "GOOGL": "Alphabet", "GOOG": "Alphabet",
    "AMZN": "Amazon", "META": "Meta Platforms", "NVDA": "NVIDIA", "TSLA": "Tesla",
    "AVGO": "Broadcom", "AMD": "AMD", "MU": "Micron", "ARM": "Arm Holdings", "MSTR": "Strategy",
    "QQQ": "ETF Nasdaq 100", "SPY": "ETF S&P 500", "DIA": "ETF Dow Jones", "IWM": "ETF Russell 2000", "EWZ": "ETF Brasil",
    "XLK": "ETF de tecnologia", "XLP": "ETF de bens de consumo essenciais", "XLE": "ETF de energia",
    "BTC": "Bitcoin", "BTC-USD": "Bitcoin", "BTCUSDT": "Bitcoin",
    "ETH": "Ethereum", "ETH-USD": "Ethereum", "ETHUSDT": "Ethereum",
    "SOL": "Solana", "SOL-USD": "Solana", "SOLUSDT": "Solana",
    "XRP": "XRP", "BNB": "BNB", "LINK": "Chainlink", "NEAR": "NEAR Protocol", "ONDO": "Ondo",
    "GC=F": "Ouro", "GOLD": "Ouro", "BZ=F": "Petróleo Brent", "BRENT": "Petróleo Brent",
    "CL=F": "Petróleo WTI", "WTI": "Petróleo WTI", "SI=F": "Prata", "SILVER": "Prata",
    "DX-Y.NYB": "índice do dólar americano", "DXY": "índice do dólar americano",
    "^VIX": "índice de volatilidade VIX", "VIX": "índice de volatilidade VIX",
    "^VXN": "volatilidade implícita do Nasdaq", "VXN": "volatilidade implícita do Nasdaq",
    "^GVZ": "volatilidade implícita do ouro", "GVZ": "volatilidade implícita do ouro",
    "^OVX": "volatilidade implícita do petróleo", "OVX": "volatilidade implícita do petróleo",
    "^VXEWZ": "volatilidade implícita do mercado brasileiro", "DVOL": "volatilidade implícita do Bitcoin",
    "US02Y": "Treasury de 2 anos", "US05Y": "Treasury de 5 anos",
    "US10Y": "Treasury de 10 anos", "US30Y": "Treasury de 30 anos",
    "EURUSD=X": "euro/dólar americano", "EURUSD": "euro/dólar americano",
    "USDJPY=X": "dólar/iene japonês", "USDJPY": "dólar/iene japonês",
    "AUDJPY=X": "dólar australiano/iene japonês", "AUDJPY": "dólar australiano/iene japonês",
    "BRL=X": "dólar/real brasileiro", "USDBRL": "dólar/real brasileiro", "USDTBRL": "USDT/real brasileiro",
    "BRLUSD": "real brasileiro/dólar americano",
    "PETR4": "Petrobras", "PETR4.SA": "Petrobras", "PBR": "Petrobras",
    "VALE3": "Vale", "VALE3.SA": "Vale", "VALE": "Vale",
    "ITUB4": "Itaú Unibanco", "ITUB4.SA": "Itaú Unibanco", "BBAS3": "Banco do Brasil", "BBAS3.SA": "Banco do Brasil",
    "BOVA11": "ETF Ibovespa", "WEGE3": "WEG", "ABEV3": "Ambev",
}


def market_report_asset_name(item: Any) -> str:
    """Return a reader-facing asset name without exposing its instrument code."""
    quote = item if isinstance(item, dict) else {"name": item}
    candidates = [quote.get(key) for key in ("symbol", "ticker", "display_symbol", "underlying")]
    symbol = next((str(value).strip().upper() for value in candidates if value), "")
    normalized_symbol = symbol.removesuffix(".SA")
    mapped = _REPORT_ASSET_LABELS.get(symbol) or _REPORT_ASSET_LABELS.get(normalized_symbol)
    if not mapped:
        di_match = re.fullmatch(r"DI1[A-Z](\d{2})", symbol)
        if di_match:
            mapped = f"DI futuro com vencimento em 20{di_match.group(1)}"

    name = str(quote.get("name") or quote.get("display_name") or "").strip()
    for candidate in candidates:
        if candidate:
            code = re.escape(str(candidate).strip())
            name = re.sub(rf"(?<![A-Za-z0-9]){code}(?![A-Za-z0-9])", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\b(?:NASDAQ|NYSE|NYSEARCA|B3|BINANCE|BINANCEUS|OKX|BINGX|DERIBIT)\s*[:/]\s*", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\b(?:NASDAQ|NYSE|NYSEARCA|BINANCE|BINANCEUS|OKX|BINGX|DERIBIT)\b", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s*\((?:[A-Z][A-Z0-9]{0,7}\s*:\s*)?[A-Z0-9^][A-Z0-9^.=/-]{1,18}\)", "", name)
    name = " ".join(name.split()).strip(" ·|–—-:[]()")
    if name and not re.fullmatch(r"\^?[A-Z0-9]{1,8}(?:[.=/-][A-Z0-9]{1,8})?", name):
        return mapped or name
    if mapped:
        return mapped
    quote_class = str(quote.get("quote_class") or "").lower()
    generic = {
        "equity": "ação sem nome cadastrado", "crypto": "criptoativo sem nome cadastrado",
        "commodity": "commodity sem nome cadastrado", "treasury": "Treasury sem prazo identificado",
        "di": "contrato DI sem vencimento identificado", "fx": "par cambial sem nome cadastrado",
        "volatility": "indicador de volatilidade sem nome cadastrado",
    }
    return generic.get(quote_class, "ativo sem nome cadastrado")


def replace_market_report_asset_codes(text: Any, items: Any = None) -> str:
    """Replace known instrument codes in reader-facing report prose with asset names."""
    result = str(text or "")
    aliases = dict(_REPORT_ASSET_LABELS)
    quote_names = []
    for item in items if isinstance(items, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        label = market_report_asset_name(item)
        name = str(item.get("name") or item.get("display_name") or "").strip()
        if name and name.casefold() != label.casefold():
            quote_names.append((name, label))
        for key in ("symbol", "ticker", "display_symbol", "underlying"):
            code = str(item.get(key) or "").strip()
            if len(code) > 2:
                aliases[code.upper()] = label
    for name, label in sorted(quote_names, key=lambda pair: len(pair[0]), reverse=True):
        result = re.sub(re.escape(name), label, result, flags=re.IGNORECASE)
    codes = sorted(aliases, key=len, reverse=True)
    code_pattern = re.compile(
        rf"(?<![A-Za-z0-9])(?:{'|'.join(re.escape(code) for code in codes)})(?![A-Za-z0-9])",
    )

    def display_code(match: re.Match[str]) -> str:
        code = match.group(0)
        label = aliases.get(code.upper())
        if not label:
            return code
        existing_prefix = label.rsplit(" ", 1)[0] if label.endswith(code.upper()) else ""
        if existing_prefix and result[:match.start()].casefold().endswith(existing_prefix.casefold() + " "):
            return code
        return label

    result = code_pattern.sub(display_code, result)
    for label in set(aliases.values()):
        result = re.sub(rf"({re.escape(label)})\s*\(\s*{re.escape(label)}\s*\)", r"\1", result, flags=re.IGNORECASE)
        if label.startswith("índice "):
            short_name = label.removeprefix("índice ")
            result = re.sub(rf"\b{re.escape(short_name)}\s*\(\s*{re.escape(label)}\s*\)", label, result, flags=re.IGNORECASE)
    return result


def _text(value: Any, limit: int = 420) -> str:
    if value is None:
        return ""
    value = " ".join(str(value).split())
    return value[:limit]


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def _pct(value: Any) -> str:
    number = _number(value)
    return f"{number:+.2f}%" if number is not None else "indisponível"


def _snapshot(
    page_id: str,
    page_label: str,
    asset_classes: list[str],
    summary: str,
    *,
    signals: list[str] | None = None,
    metrics: dict[str, Any] | None = None,
    source: str = "Motor existente do dashboard",
    status: str = "available",
    limitations: list[str] | None = None,
    data_as_of: str | None = None,
    source_updated_at: str | None = None,
    freshness_limit_seconds: int = 1800,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    content = {
        "page_id": page_id,
        "page_label": page_label,
        "asset_classes": list(dict.fromkeys(asset_classes)),
        "summary": _text(summary),
        "signals": [_text(item, 240) for item in (signals or []) if _text(item, 240)][:8],
        "metrics": {str(key): value for key, value in (metrics or {}).items() if value is not None},
        "source": _text(source, 180),
        "status": status if status in {"available", "partial", "insufficient"} else "partial",
        "limitations": [_text(item, 220) for item in (limitations or []) if _text(item, 220)][:6],
        "data_as_of": _text(data_as_of, 80) or None,
        "source_updated_at": _text(source_updated_at, 80) or None,
        "freshness_limit_seconds": max(60, int(freshness_limit_seconds)),
        "captured_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
    }
    fingerprint_source = {key: value for key, value in content.items() if key != "captured_at"}
    content["signature"] = hashlib.sha256(
        json.dumps(fingerprint_source, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:20]
    return content


def merge_page_snapshot(existing: Any, snapshot: dict[str, Any]) -> dict[str, Any]:
    current = existing if isinstance(existing, dict) else {}
    pages = current.get("pages") if isinstance(current.get("pages"), dict) else {}
    updated = dict(pages)
    previous = updated.get(snapshot["page_id"])
    if isinstance(previous, dict) and previous.get("signature") == snapshot.get("signature"):
        return current
    updated[snapshot["page_id"]] = snapshot
    return {
        "schema_version": "page_intelligence_v1",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages": updated,
    }


def crypto_terminal_snapshot(payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    regime = data.get("regime") if isinstance(data.get("regime"), dict) else {}
    operational = data.get("operational") if isinstance(data.get("operational"), dict) else {}
    onchain = regime.get("onchain") if isinstance(regime.get("onchain"), dict) else {}
    signals = list(regime.get("drivers_positive") or [])[:2] + list(regime.get("drivers_negative") or [])[:2]
    for label, rows in (("Lideres", operational.get("leaders")), ("Pressao", operational.get("laggards"))):
        if rows:
            row = rows[0]
            signals.append(
                f"{label}: {row.get('symbol', '—')} · {row.get('bias', 'sem viés')} · "
                f"24h {_pct(row.get('change_24h'))}"
            )
    for label, key in (("Realized Price", "realized_gap_pct"), ("Balanced Price", "balanced_gap_pct"), ("MVRV Z", "mvrv_z_score")):
        value = _number(onchain.get(key))
        if value is not None:
            signals.append(f"BTC vs. {label}: {value:+.2f}{'%' if key.endswith('_pct') else ''}")
    missing = list(regime.get("missing_data") or [])
    sources = []
    for key in ("binance", "coingecko", "fear_greed", "defillama", "bgeometrics"):
        item = data.get(key)
        if isinstance(item, dict) and item.get("source"):
            sources.append(str(item["source"]))
    return _snapshot(
        "crypto_terminal", "Crypto Terminal", ["crypto"],
        regime.get("summary") or f"Regime {regime.get('regime', 'indisponível')} · score {regime.get('score', '—')}/100.",
        signals=signals,
        metrics={"regime": regime.get("regime"), "score": regime.get("score"), "confidence": regime.get("confidence"),
                 "btc_realized_gap_pct": onchain.get("realized_gap_pct"), "btc_balanced_gap_pct": onchain.get("balanced_gap_pct"),
                 "missing_count": len(missing)},
        source=" · ".join(sources) or "Fontes públicas do Crypto Terminal",
        status="partial" if missing else "available",
        limitations=["Indicadores on-chain têm periodicidade própria; não são cotação intradiária."] + (["Cobertura ausente: " + ", ".join(missing[:4])] if missing else []),
        data_as_of=onchain.get("date") or regime.get("updated_at"), freshness_limit_seconds=900, now=now,
        source_updated_at=regime.get("updated_at"),
    )


def terminal_trading_snapshot(brief: Any, source_updated_at: str | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    data = brief if isinstance(brief, dict) else {}
    signals = list(data.get("evidence") or [])[:5]
    signals.extend(f"Confirmação: {item}" for item in (data.get("confirms") or [])[:2])
    signals.extend(f"Divergência: {item}" for item in (data.get("divergences") or [])[:2])
    limitations = list(data.get("quality_notes") or [])[:5]
    if data.get("caveat"):
        limitations.append(str(data["caveat"]))
    return _snapshot(
        "terminal_trading", "Terminal de Trading", ["world_indices", "us_rates", "br_di", "fx", "brazil_em", "commodities"],
        str(data.get("headline") or "Leitura integrada indisponível."),
        signals=signals, metrics={"available": data.get("available"), "evidence_count": len(data.get("evidence") or [])},
        source="Leitura integrada do Terminal · snapshot global, DI, RTD e fluxo quando disponíveis",
        status="available" if data.get("available") else "insufficient", limitations=limitations,
        data_as_of=source_updated_at, source_updated_at=source_updated_at,
        freshness_limit_seconds=900, now=now,
    )


def terminal_global_snapshot(performance: Any, sources: Any = None, tick_ages: Any = None, *, window: str = "sessão atual", now: datetime | None = None) -> dict[str, Any]:
    values = performance if isinstance(performance, dict) else {}
    source_map = sources if isinstance(sources, dict) else {}
    ws_ages = tick_ages if isinstance(tick_ages, dict) else {}
    class_map = {
        "S&P 500": "world_indices", "Nasdaq 100": "world_indices",
        "Ouro": "commodities", "Petróleo Brent": "commodities",
        "DXY": "fx", "Treasury 2Y": "us_rates", "Treasury 10Y": "us_rates", "Treasury 30Y": "us_rates",
    }
    signals = []
    classes = set()
    for label, value in values.items():
        number = _number(value)
        if number is None or label not in class_map:
            continue
        classes.add(class_map[label])
        unit = "% relativo ao yield" if str(label).startswith("Treasury") else "%"
        ws_note = f" · tick WS {ws_ages[label]}s" if label in ws_ages else " · sem tick WS fresco; candle 5 min"
        signals.append(f"{label}: {number:+.2f}{unit}{ws_note}")
    source_names = []
    for label in values:
        detail = source_map.get(label) if isinstance(source_map.get(label), dict) else {}
        if detail.get("provider"):
            source_names.append(f"{label} {detail['provider']}")
    return _snapshot(
        "terminal_global", "Terminal Global · Intraday Performance", sorted(classes),
        f"Comparação desde a abertura do dia ({window}); {len(signals)} séries válidas.",
        signals=signals, metrics={"series": len(signals), "websocket_ticks": len(ws_ages)},
        source="Candles públicos de 5 min" + (" · " + ", ".join(source_names[:5]) if source_names else "") + " · WebSocket acrescenta somente o tick mais recente",
        status="available" if signals else "insufficient",
        limitations=["Treasuries representam variação percentual relativa do yield, não pontos-base; contratos de índices e commodities podem ser sintéticos."],
        freshness_limit_seconds=180, now=now,
    )


def summary_page_snapshot(
    changes: Any,
    brief_rows: Any,
    cross_asset_rows: Any,
    calendar_scenario_history: Any = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Capture the Resumo page's existing interpretation for the Market Report."""
    changes = changes if isinstance(changes, dict) else {}
    signals = []
    summary_parts = []

    def clean_text(value: Any) -> str:
        text = str(value or "")
        text = re.sub(r"\s*[·|]\s*cobertura\s+\d+\s*/\s*\d+", "", text, flags=re.IGNORECASE)
        text = re.sub(r"aguarda(?:ndo)?\s+(?:o\s+)?ticks?\s+fresc[oa]s?(?:\s+da\s+\w+)?", "aguarda atualização da cotação", text, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", text).strip(" ·")

    for row in brief_rows if isinstance(brief_rows, list) else []:
        if not isinstance(row, (tuple, list)) or len(row) < 4:
            continue
        title, summary, detail, status = (list(row) + [""] * 4)[:4]
        title, summary, detail, status = map(clean_text, (title, summary, detail, status))
        summary_parts.append(f"{title}: {summary}")
        signals.append(f"{title}: {summary} · {status}" + (f" · {detail}" if detail else ""))

    cross_rows = [row for row in cross_asset_rows if isinstance(row, dict)] if isinstance(cross_asset_rows, list) else []
    cross_ranked = []
    for row in cross_rows:
        score = _number(row.get("score"))
        movement = _number(row.get("movement"))
        if score is not None and movement is not None and abs(score) >= 1:
            cross_ranked.append((score, movement, row))
    relative_moves = []
    for score, movement, row in sorted(cross_ranked, key=lambda item: abs(item[0]), reverse=True)[:3]:
        relative_moves.append(
            f"{row.get('label') or row.get('key')} ({row.get('class')}): {score:+.1f}x da faixa típica, "
            f"movimento {movement:+.2f} {row.get('unit') or '%'}"
        )
    if relative_moves:
        signals.append("Mapa cross-asset · maiores movimentos relativos à própria classe: " + "; ".join(relative_moves))

    scenario_rows = [item for item in calendar_scenario_history if isinstance(item, dict)] if isinstance(calendar_scenario_history, list) else []
    today = now.date().isoformat() if now else None
    current_scenarios = [item for item in scenario_rows if not today or str(item.get("date") or "") == today]
    calendar_scenarios = []
    captured_scenarios = 0
    for item in reversed(current_scenarios):
        pre = item.get("pre") if isinstance(item.get("pre"), dict) else {}
        post = item.get("post") if isinstance(item.get("post"), dict) else {}
        if not pre and not post:
            continue
        actual = post.get("actual") or "dado ainda não divulgado"
        consensus = post.get("forecast") or pre.get("forecast") or "consenso indisponível"
        surprise = post.get("surprise_label") or "resultado pendente"
        before = pre.get("operational_summary") or pre.get("risk_classification") or "cenário pré-evento não registrado"
        after = post.get("operational_summary") or post.get("risk_classification") or surprise
        calendar_scenarios.append(
            clean_text(
                f"{item.get('event') or 'Evento'}: antes {before}; resultado {actual} vs. consenso {consensus} "
                f"({surprise}); cenário posterior {after}"
            )
        )
        captured_scenarios += 1
        if captured_scenarios >= 2:
            break

    valid_moves = sum(
        _number(item.get("pct")) is not None or _number(item.get("delta")) is not None
        for item in changes.values() if isinstance(item, dict)
    )
    summary_text = "Resumo do dia: " + "; ".join(summary_parts)
    status = "available" if valid_moves else "partial" if captured_scenarios else "insufficient"
    snapshot = _snapshot(
        "summary", "Resumo · análise do dia e leitura cruzada",
        ["world_indices", "us_equities", "us_rates", "br_di", "fx", "brazil_em", "commodities", "crypto", "volatility"],
        summary_text or "A página Resumo ainda não produziu uma leitura integrada.",
        signals=signals,
        metrics={"assets_with_reference": valid_moves, "cross_asset_points": len(cross_rows), "calendar_scenarios": len(current_scenarios)},
        source="Página Resumo · análise do dia, leitura cruzada e cenários do calendário",
        status=status,
        limitations=["A leitura cruzada normaliza movimentos dentro de cada classe; bases de 24h, fechamento e yields não são diretamente equivalentes."],
        freshness_limit_seconds=1800,
        now=now,
    )
    snapshot["calendar_scenarios"] = calendar_scenarios
    return snapshot


def fx_command_center_snapshot(payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    regime = data.get("regime") if isinstance(data.get("regime"), dict) else {}
    brief = data.get("market_brief") if isinstance(data.get("market_brief"), dict) else {}
    signals = [str(regime.get("summary") or "").strip()]
    for label, key in (("USD", "USD"), ("risco", "RISK"), ("juros EUA", "RATES"), ("Treasuries", "TREASURIES")):
        if regime.get(key):
            signals.append(f"{label}: {regime[key]}")
    signals.extend(str(item) for item in (brief.get("confirms") or [])[:3])
    signals.extend(f"Divergência: {item}" for item in (brief.get("divergences") or [])[:3])
    limitations = list(brief.get("notes") or [])[:5]
    limitations.append("Pares e fatores podem usar candles de 5 min ou fontes distintas; não presumir sincronização sem confirmação explícita.")
    best = data.get("best_expression") if isinstance(data.get("best_expression"), dict) else {}
    if best.get("Par"):
        signals.append(f"Best Expression: {best.get('Direcao', '—')} {best['Par']} · score relativo {best.get('Score', '—')} (não é probabilidade).")
    return _snapshot(
        "fx_command_center", "FX Command Center", ["fx", "us_rates", "world_indices", "commodities"],
        str(regime.get("summary") or "Leitura cambial indisponível."),
        signals=signals, metrics={"usd_regime": regime.get("USD"), "risk_regime": regime.get("RISK"), "rates_regime": regime.get("RATES"), "covered_pairs": sum((data.get("strength_coverage") or {}).values())},
        source="FX Command Center · força relativa, candles e drivers globais conforme cobertura",
        status="available" if data.get("updated_at") and regime else "insufficient",
        limitations=limitations, data_as_of=data.get("updated_at"), source_updated_at=data.get("updated_at"),
        freshness_limit_seconds=600, now=now,
    )


def cryptodash_snapshot(quotes: Any, *, now: datetime | None = None) -> dict[str, Any]:
    rows = [item for item in (quotes or []) if isinstance(item, dict)] if isinstance(quotes, list) else []
    class_map = {
        "cripto": "crypto", "7 magníficas": "us_equities", "índices": "world_indices",
        "ações/etfs": "us_equities", "commodities": "commodities", "fx": "fx",
    }
    classes = {class_map.get(str(item.get("asset_class") or "").casefold()) for item in rows}
    classes.discard(None)
    fresh_rows = [item for item in rows if str(item.get("source") or "").casefold() == "websocket" and not item.get("stale")]
    signals = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in rows:
        asset_class = class_map.get(str(item.get("asset_class") or "").casefold())
        if asset_class:
            grouped.setdefault(asset_class, []).append(item)
    for asset_class, members in grouped.items():
        valid = [item for item in members if _number(item.get("change_pct_24h")) is not None]
        if not valid:
            continue
        leader = max(valid, key=lambda item: _number(item.get("change_pct_24h")) or 0)
        laggard = min(valid, key=lambda item: _number(item.get("change_pct_24h")) or 0)
        label = str(leader.get("asset_class") or asset_class)
        signals.append(f"{label}: maior alta {leader.get('display_name') or leader.get('asset')} {_pct(leader.get('change_pct_24h'))}; maior queda {laggard.get('display_name') or laggard.get('asset')} {_pct(laggard.get('change_pct_24h'))}.")
    limitations = []
    if len(fresh_rows) < len(rows):
        limitations.append(f"WebSocket fresco em {len(fresh_rows)}/{len(rows)} ativos; os demais podem estar em fallback REST ou sem tick confirmado.")
    limitations.append("Cotações de 24h de exchanges e derivativos são proxies; instrumentos sintéticos não equivalem ao ativo à vista.")
    return _snapshot(
        "cryptodash", "CRIPTO DASH", sorted(classes),
        f"Grade de {len(rows)} ativos; WebSocket fresco em {len(fresh_rows)}; resumo por classe baseado na variação reportada em 24h.",
        signals=signals, metrics={"assets": len(rows), "websocket_fresh": len(fresh_rows)},
        source="Binance, BingX e OKX · WebSocket com fallback REST conforme ativo",
        status="available" if rows else "insufficient", limitations=limitations,
        data_as_of=None, freshness_limit_seconds=120, now=now,
    )


def _signal_text(row: Any, default_label: str) -> str:
    if not isinstance(row, dict):
        return _text(row, 240)
    parts = [str(row.get("pair") or row.get("symbol") or row.get("asset") or default_label)]
    state = row.get("state") or row.get("signal") or row.get("direction") or row.get("regime")
    if state:
        parts.append(str(state))
    zscore = _number(row.get("zscore", row.get("z_spread", row.get("z_divergence"))))
    if zscore is not None:
        parts.append(f"Z {zscore:+.2f}")
    for field, label in (("guidance", "operacional"), ("action_guidance", "condição"), ("reason", "motivo")):
        if row.get(field):
            parts.append(f"{label}: {row[field]}")
            break
    return _text(" · ".join(parts), 240)


def watchlist_quant_snapshot(payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    signals: list[str] = []
    limitations: list[str] = []
    pair = data.get("benchmark_pair_trade")
    anomaly = data.get("return_anomaly")
    for label, item in (("Pair trade S&P/Nasdaq", pair), ("Anomalia de retornos", anomaly)):
        if isinstance(item, dict) and item.get("ready"):
            signals.append(_signal_text(item, label))
        elif isinstance(item, dict) and item.get("reason"):
            limitations.append(f"{label}: {item['reason']}")
    for key, label in (("cointegration", "Cointegração"), ("momentum", "Momentum"), ("mean_reversion", "Mean reversion"), ("volatility", "Volatilidade")):
        rows = data.get(key) or []
        if rows:
            signals.extend(_signal_text(row, label) for row in rows[:2])
    assets = int(data.get("assets_loaded") or 0)
    realtime = int(data.get("screen_realtime_assets") or 0)
    if realtime < assets:
        limitations.append(f"{assets - realtime} ativos usam fechamento diário, não tick ao vivo.")
    if not signals:
        limitations.append("Nenhuma categoria retornou sinal elegível nesta captura.")
    return _snapshot(
        "watchlist_quant", "Watchlist Quant", ["world_indices", "us_equities", "brazil_em", "fx", "crypto", "commodities"],
        f"Screening de {assets} ativos; preço WebSocket fresco em {realtime}; sinais são hipóteses quantitativas do motor existente.",
        signals=signals, metrics={"assets_loaded": assets, "realtime_assets": realtime, "daily_assets": data.get("screen_daily_assets")},
        source="Watchlist Quant · histórico diário e WebSocket quando disponível",
        status="available" if signals else "insufficient", limitations=limitations,
        data_as_of=data.get("generated_at"), freshness_limit_seconds=600, now=now,
        source_updated_at=data.get("generated_at"),
    )


def terminal_b3_snapshot(report: Any, screen_data: Any = None, valuation_data: Any = None, *, readings: list[str] | None = None, now: datetime | None = None) -> dict[str, Any]:
    report = report if isinstance(report, dict) else {}
    screen = screen_data if isinstance(screen_data, dict) else {}
    valuation = valuation_data if isinstance(valuation_data, dict) else {}
    signals = list(readings or [])[:3]
    dre_rows = sorted((screen.get("rows") or []), key=lambda item: _number(item.get("score")) if _number(item.get("score")) is not None else -1, reverse=True)
    for row in dre_rows[:2]:
        if _number(row.get("score")) is not None:
            signals.append(f"DRE {row.get('symbol')}: {row.get('classification', 'sem classe')} · score {float(row['score']):.1f}/100 · exercício {row.get('latest_period') or 'sem data'}")
    value_rows = valuation.get("rows") or []
    cheaper = [row for row in value_rows if (_number(row.get("graham_discount_pct")) or 0) > 0]
    expensive = [row for row in value_rows if (_number(row.get("graham_discount_pct")) or 0) < 0]
    if cheaper:
        best = max(cheaper, key=lambda row: _number(row.get("graham_discount_pct")) or 0)
        signals.append(f"Graham abaixo da referência: {best.get('symbol')} · margem matemática {float(best['graham_discount_pct']):+.1f}%")
    if expensive:
        worst = min(expensive, key=lambda row: _number(row.get("graham_discount_pct")) or 0)
        signals.append(f"Graham acima da referência: {worst.get('symbol')} · diferença {abs(float(worst['graham_discount_pct'])):.1f}%")
    coverage = report.get("coverage") or {}
    limitations = []
    if not screen:
        limitations.append("Screening DRE depende de atualização manual no Terminal B3; nenhuma captura recente disponível.")
    if not valuation:
        limitations.append("Graham/valuation depende de atualização manual no Terminal B3; nenhuma captura recente disponível.")
    if report.get("latest_session"):
        limitations.append("Rotação e fundamentos de mercado são baseados em fechamentos diários, não em cotação intradiária.")
    return _snapshot(
        "terminal_b3", "Terminal B3", ["brazil_em"],
        f"Amostra B3: {coverage.get('available', 0)}/{coverage.get('universe', 0)} ativos; sessão {report.get('latest_session') or 'indisponível'}; BOVA11 5 pregões {_number((report.get('benchmark') or {}).get('weekly')) if (report.get('benchmark') or {}).get('weekly') is not None else '—'}.",
        signals=signals, metrics={"available_assets": coverage.get("available"), "universe": coverage.get("universe"),
            "dre_scored": (screen.get("coverage") or {}).get("available"), "graham_covered": (valuation.get("coverage") or {}).get("graham")},
        source="Terminal B3 · Yahoo Finance diário; DRE/valuation conforme fontes exibidas na página",
        status="available" if report.get("rows") else "insufficient",
        limitations=limitations, data_as_of=report.get("latest_session"), source_updated_at=report.get("updated_at"),
        freshness_limit_seconds=12 * 3600, now=now,
    )


def monitor_br_snapshot(payload: Any, briefing: Any = None, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    briefing = briefing if isinstance(briefing, dict) else {}
    points = briefing.get("points") or []
    signals = [f"{item.get('title')}: {item.get('text')}" for item in points[:5] if isinstance(item, dict)]
    official = data.get("official") or {}
    limitations = ["Séries oficiais têm calendários e defasagens próprios; consulte a data de referência em cada indicador."]
    return _snapshot(
        "monitor_br", "Monitor BR", ["brazil_em", "br_di", "fx"],
        f"Leitura Brasil com {len(points)} blocos explicativos; dados oficiais BCB/IBGE e expectativas Focus, sem confundir publicação macro com preço em tempo real.",
        signals=signals,
        metrics={"selic": (official.get("selic") or {}).get("value"), "ipca": (official.get("ipca") or {}).get("value"),
                 "ibc_br": (official.get("ibc_br") or {}).get("value"), "flow_5d": (data.get("foreign_flow") or {}).get("net_5d_millions")},
        source="Monitor BR · BCB, IBGE, Focus, DI e fluxo B3 conforme cobertura",
        status="available" if points else "insufficient", limitations=limitations,
        data_as_of=data.get("updated_at"), freshness_limit_seconds=24 * 3600, now=now,
        source_updated_at=data.get("updated_at"),
    )


def renda_fixa_br_snapshot(payload: Any, intelligence: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    reading = intelligence if isinstance(intelligence, dict) else {}
    signals = [str(reading.get("summary") or "Leitura de renda fixa indisponível.")]
    if _number(reading.get("di_slope")) is not None:
        signals.append(
            f"Curva DI {reading.get('di_curve_read', 'sem classificação')}: ponta longa menos curta "
            f"{float(reading['di_slope']):+.2f} p.p. · {reading.get('di_contracts', 0)} vencimentos."
        )
    if _number(reading.get("implied_inflation")) is not None:
        signals.append(f"Inflação implícita aproximada: {float(reading['implied_inflation']):.2f}% a.a. · {reading.get('inflation_pairs', 0)} pares comparáveis.")
    if _number(reading.get("median_rate_change_5d")) is not None:
        signals.append(f"Taxa mediana do Tesouro em 5 pregões: {float(reading['median_rate_change_5d']):+.2f} p.p.")
    if _number(reading.get("median_pu_change_5d")) is not None:
        signals.append(f"PU mediano do Tesouro em 5 pregões: {float(reading['median_pu_change_5d']):+.2f}%.")
    return _snapshot(
        "renda_fixa_br", "Renda Fixa BR", ["br_di"],
        str(reading.get("summary") or "Leitura de renda fixa indisponível."),
        signals=signals, metrics={"di_slope_pp": reading.get("di_slope"), "di_contracts": reading.get("di_contracts"), "implied_inflation": reading.get("implied_inflation"), "as_of": reading.get("as_of")},
        source=str(data.get("source") or "Tesouro Transparente · DI conforme fonte exibida no dashboard"),
        status="available" if reading.get("as_of") or reading.get("di_contracts") else "insufficient",
        limitations=["Taxas e preços do Tesouro têm atualização por pregão; inflação implícita é aproximação de pares com vencimentos próximos."],
        data_as_of=reading.get("as_of") or data.get("latest_date"),
        source_updated_at=reading.get("as_of") or data.get("latest_date"),
        freshness_limit_seconds=3 * 24 * 3600, now=now,
    )


def macro_monitor_snapshot(payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    regime = data.get("regime") or {}
    narrative = data.get("weekly_narrative") or {}
    signals = [str(item) for item in (narrative.get("bullets") or [])[:5]]
    signals.extend(
        f"{item.get('name')}: {item.get('reading')} (score {_number(item.get('score')):+.2f})"
        for item in (data.get("top_series") or [])[:2] if isinstance(item, dict) and _number(item.get("score")) is not None
    )
    return _snapshot(
        "monitor_macro", "Monitor Macro", ["world_indices", "us_rates", "fx", "commodities"],
        f"{regime.get('regime', 'Regime indisponível')} · Fed {regime.get('fed_bias', 'sem viés')} · risco {regime.get('risk_bias', 'sem leitura')} · {narrative.get('conclusion', '')}",
        signals=signals, metrics={"macro_score": regime.get("macro_score"), "confidence": regime.get("confidence"), "events": len(data.get("events") or [])},
        source="Monitor Macro · FRED estrutural + calendário USD/BRL",
        status="available" if regime else "insufficient", limitations=["FRED é estrutural e periódico; evento divulgado não implica atualização instantânea de todas as séries."],
        data_as_of=data.get("updated_at"), source_updated_at=data.get("updated_at"), freshness_limit_seconds=6 * 3600, now=now,
    )


def oil_snapshot(fundamentals: Any, reading: Any, *, now: datetime | None = None) -> dict[str, Any]:
    data = fundamentals if isinstance(fundamentals, dict) else {}
    quant = reading if isinstance(reading, dict) else {}
    signals = [f"{item.get('driver')}: {item.get('direction')} ({item.get('basis')})" for item in (quant.get("components") or [])[:5] if isinstance(item, dict)]
    if quant.get("price_confirmation"):
        signals.append(str(quant["price_confirmation"]))
    if quant.get("hormuz"):
        signals.append("AIS de Ormuz é contexto separado; não compõe o score de balanço.")
    return _snapshot(
        "oil", "Petróleo", ["commodities"],
        f"{quant.get('label', 'Leitura indisponível')} · score {quant.get('score', '—')} · EIA até {quant.get('latest_period') or data.get('latest_period') or 'período indisponível'} · idade {quant.get('age_days', '—')} dias.",
        signals=signals, metrics={"score": quant.get("score"), "confidence": quant.get("confidence_score"), "age_days": quant.get("age_days"), "direction": quant.get("direction")},
        source=str(data.get("source") or "EIA WPSR público"),
        status="available" if quant.get("available") else "partial",
        limitations=[str(quant.get("method_note") or "Balanço semanal; não é cotação nem previsão direcional.")],
        data_as_of=quant.get("latest_period") or data.get("latest_period"), source_updated_at=data.get("fetched_at"),
        freshness_limit_seconds=7 * 24 * 3600, now=now,
    )


def volatility_snapshot(asset: str, interpretation: Any, quality: Any, captured_at: str, *, now: datetime | None = None) -> dict[str, Any]:
    reading = interpretation if isinstance(interpretation, dict) else {}
    quality = quality if isinstance(quality, dict) else {}
    signals = [f"{item.get('title')}: {item.get('text')}" for item in (reading.get("sections") or []) if isinstance(item, dict)]
    limits = list(reading.get("limitations") or [])
    if reading.get("disclaimer"):
        limits.append(str(reading["disclaimer"]))
    complete = reading.get("status") == "LEITURA DISPONÍVEL"
    return _snapshot(
        "volatility", "Volatility Intelligence", ["volatility", "crypto"],
        str(reading.get("headline") or f"{asset}: interpretação indisponível."),
        signals=signals, metrics={"asset": asset, "fresh_quotes": quality.get("fresh_quotes"), "normalized_quotes": quality.get("normalized_quotes"), "status": reading.get("status")},
        source="Deribit REST/WebSocket · superfície de opções",
        status="available" if complete else "partial", limitations=limits,
        data_as_of=captured_at, source_updated_at=captured_at, freshness_limit_seconds=120, now=now,
    )


PAGE_REGISTRY = {
    "summary": {"label": "Resumo · análise do dia e leitura cruzada", "asset_classes": ["world_indices", "us_equities", "us_rates", "br_di", "fx", "brazil_em", "commodities", "crypto", "volatility"]},
    "terminal_global": {"label": "Terminal Global · Intraday Performance", "asset_classes": ["world_indices", "us_rates", "fx", "commodities"]},
    "terminal_trading": {"label": "Terminal de Trading", "asset_classes": ["world_indices", "us_rates", "br_di", "fx", "brazil_em", "commodities"]},
    "fx_command_center": {"label": "FX Command Center", "asset_classes": ["fx", "us_rates", "world_indices", "commodities"]},
    "cryptodash": {"label": "CRIPTO DASH", "asset_classes": ["crypto", "us_equities", "world_indices", "commodities", "fx"]},
    "crypto_terminal": {"label": "Crypto Terminal", "asset_classes": ["crypto"]},
    "watchlist_quant": {"label": "Watchlist Quant", "asset_classes": ["world_indices", "us_equities", "brazil_em", "fx", "crypto", "commodities"]},
    "terminal_b3": {"label": "Terminal B3", "asset_classes": ["brazil_em"]},
    "monitor_br": {"label": "Monitor BR", "asset_classes": ["brazil_em", "br_di", "fx"]},
    "renda_fixa_br": {"label": "Renda Fixa BR", "asset_classes": ["br_di"]},
    "monitor_macro": {"label": "Monitor Macro", "asset_classes": ["world_indices", "us_rates", "fx", "commodities"]},
    "oil": {"label": "Petróleo", "asset_classes": ["commodities"]},
    "volatility": {"label": "Volatility Intelligence", "asset_classes": ["volatility", "crypto"]},
}


def assess_page_snapshots(payload: Any, *, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    pages = payload.get("pages", {}) if isinstance(payload, dict) else {}
    result = []
    for page_id, descriptor in PAGE_REGISTRY.items():
        raw = pages.get(page_id) if isinstance(pages, dict) else None
        if not isinstance(raw, dict):
            result.append({**descriptor, "page_id": page_id, "status": "not_captured", "summary": "Ainda não há captura persistida desta página."})
            continue
        timestamp = raw.get("source_updated_at") or raw.get("captured_at")
        try:
            try:
                captured = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
            except ValueError:
                captured = datetime.strptime(str(timestamp), "%d/%m/%Y %H:%M:%S")
            if captured.tzinfo is None:
                captured = captured.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
            age = max(0.0, (now.astimezone(timezone.utc) - captured.astimezone(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            age = None
        limit = max(60, int(raw.get("freshness_limit_seconds") or 1800))
        status = str(raw.get("status") or "partial")
        if age is None:
            status = "unknown_time"
        elif age > limit:
            status = "stale"
        signals_usable = status in {"available", "partial"}
        result.append({
            **raw,
            "source_status": raw.get("status") or "partial",
            "status": status,
            "signals_usable": signals_usable,
            "age_seconds": age,
            "asset_classes": raw.get("asset_classes") or descriptor["asset_classes"],
        })
    return result
