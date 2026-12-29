"""CFTC COT collection and deterministic positioning analytics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import math
from typing import Any

import requests


CFTC_API = "https://publicreporting.cftc.gov/resource/{dataset_id}.json"
TFF_DATASET = "udgc-27he"
DISAGGREGATED_DATASET = "rxbv-e226"
DEFAULT_HISTORY_LIMIT = 260
MIN_HISTORY_FOR_STATS = 52
NEUTRAL_NET_THRESHOLD_PP = 0.1


@dataclass(frozen=True)
class CFTCMarket:
    asset: str
    asset_class: str
    dataset_id: str
    code: str
    contract: str
    mapping_note: str


CFTC_MARKETS = (
    CFTCMarket("S&P 500", "Índices", TFF_DATASET, "13874A", "E-MINI S&P 500 - CME", "Futuro E-mini do índice; não representa ações individuais."),
    CFTCMarket("Nasdaq 100", "Índices", TFF_DATASET, "209742", "NASDAQ MINI - CME", "Futuro do Nasdaq 100; não representa ações individuais."),
    CFTCMarket("Russell 2000", "Índices", TFF_DATASET, "239747", "MICRO E-MINI RUSSELL 2000 - CME", "Contrato micro do futuro do Russell 2000."),
    CFTCMarket("DXY", "Dólar e FX", TFF_DATASET, "098662", "USD INDEX - ICE Futures U.S.", "Futuro do índice do dólar; composição e convenção próprias."),
    CFTCMarket("VIX", "Volatilidade", TFF_DATASET, "1170E1", "VIX FUTURES - Cboe Futures Exchange", "Futuros de VIX; não são o índice spot nem opções individuais."),
    CFTCMarket("Treasury 2 anos", "Juros EUA", TFF_DATASET, "042601", "UST 2Y NOTE - CBOT", "Futuro de Treasury de 2 anos; não é o yield spot."),
    CFTCMarket("Treasury 5 anos", "Juros EUA", TFF_DATASET, "044601", "UST 5Y NOTE - CBOT", "Futuro de Treasury de 5 anos; não é o yield spot."),
    CFTCMarket("Treasury 10 anos", "Juros EUA", TFF_DATASET, "043602", "UST 10Y NOTE - CBOT", "Futuro de Treasury de 10 anos; não é o yield spot."),
    CFTCMarket("Treasury longo", "Juros EUA", TFF_DATASET, "020601", "UST BOND - CBOT", "Futuro de Treasury Bond, referência da ponta longa; não equivale a um yield spot de 30 anos."),
    CFTCMarket("Euro FX", "Dólar e FX", TFF_DATASET, "099741", "EURO FX - CME", "Futuro de euro cotado contra dólar; referência para EUR/USD."),
    CFTCMarket("Iene", "Dólar e FX", TFF_DATASET, "097741", "JAPANESE YEN - CME", "Futuro de iene; sua direção pode ser inversa à cotação USD/JPY."),
    CFTCMarket("Libra", "Dólar e FX", TFF_DATASET, "096742", "BRITISH POUND - CME", "Futuro de libra cotado contra dólar; referência para GBP/USD."),
    CFTCMarket("Dólar canadense", "Dólar e FX", TFF_DATASET, "090741", "CANADIAN DOLLAR - CME", "Futuro de dólar canadense; convenção própria do contrato."),
    CFTCMarket("Franco suíço", "Dólar e FX", TFF_DATASET, "092741", "SWISS FRANC - CME", "Futuro de franco suíço; convenção própria do contrato."),
    CFTCMarket("Dólar australiano", "Dólar e FX", TFF_DATASET, "232741", "AUSTRALIAN DOLLAR - CME", "Futuro de dólar australiano; convenção própria do contrato."),
    CFTCMarket("Real brasileiro", "Dólar e FX", TFF_DATASET, "102741", "BRAZILIAN REAL - CME", "Futuro de real na CME; não é DI nem contrato da B3."),
    CFTCMarket("Dólar neozelandês", "Dólar e FX", TFF_DATASET, "112741", "NZ DOLLAR - CME", "Futuro de dólar neozelandês; convenção própria do contrato."),
    CFTCMarket("Bitcoin", "Cripto", TFF_DATASET, "133741", "BITCOIN - CME", "Futuro CME de Bitcoin; não é BTC spot, perpétuo nem opção Deribit."),
    CFTCMarket("Ether", "Cripto", TFF_DATASET, "146021", "ETHER CASH SETTLED - CME", "Futuro CME de Ether; não é ETH spot, perpétuo nem opção Deribit."),
    CFTCMarket("Petróleo WTI", "Commodities", DISAGGREGATED_DATASET, "067411", "CRUDE OIL, LIGHT SWEET-WTI - ICE Futures Europe", "Futuro WTI da ICE; contrato de referência, não a cotação spot."),
    CFTCMarket("Petróleo Brent", "Commodities", DISAGGREGATED_DATASET, "06765T", "BRENT LAST DAY - NYMEX", "Futuro Brent Last Day da NYMEX; contrato de referência."),
    CFTCMarket("Ouro", "Commodities", DISAGGREGATED_DATASET, "088691", "GOLD - COMEX", "Futuro de ouro COMEX; não é GLD."),
    CFTCMarket("Prata", "Commodities", DISAGGREGATED_DATASET, "084691", "SILVER - COMEX", "Futuro de prata COMEX; não é SLV."),
    CFTCMarket("Cobre", "Commodities", DISAGGREGATED_DATASET, "085692", "COPPER #1 - COMEX", "Futuro de cobre COMEX."),
    CFTCMarket("Gás natural", "Commodities", DISAGGREGATED_DATASET, "023651", "NAT GAS NYME - NYMEX", "Futuro de gás natural Henry Hub; não representa todo o mercado global."),
    CFTCMarket("Platina", "Commodities", DISAGGREGATED_DATASET, "076651", "PLATINUM - NYMEX", "Futuro de platina NYMEX."),
    CFTCMarket("Paládio", "Commodities", DISAGGREGATED_DATASET, "075651", "PALLADIUM - NYMEX", "Futuro de paládio NYMEX."),
)


COMMON_FIELDS = (
    "market_and_exchange_names",
    "report_date_as_yyyy_mm_dd",
    "cftc_contract_market_code",
    "commodity_name",
    "open_interest_all",
    "contract_units",
    "futonly_or_combined",
)

TFF_POSITION_FIELDS = (
    "dealer_positions_long_all", "dealer_positions_short_all", "dealer_positions_spread_all",
    "asset_mgr_positions_long", "asset_mgr_positions_short", "asset_mgr_positions_spread",
    "lev_money_positions_long", "lev_money_positions_short", "lev_money_positions_spread",
    "other_rept_positions_long", "other_rept_positions_short", "other_rept_positions_spread",
    "nonrept_positions_long_all", "nonrept_positions_short_all",
)

DISAGG_POSITION_FIELDS = (
    "prod_merc_positions_long", "prod_merc_positions_short",
    "swap_positions_long_all", "swap__positions_short_all", "swap__positions_spread_all",
    "m_money_positions_long_all", "m_money_positions_short_all", "m_money_positions_spread",
    "other_rept_positions_long", "other_rept_positions_short", "other_rept_positions_spread",
    "nonrept_positions_long_all", "nonrept_positions_short_all",
)

PARTICIPANT_FIELDS = {
    TFF_DATASET: {
        "Dealers": ("dealer_positions_long_all", "dealer_positions_short_all", "dealer_positions_spread_all"),
        "Asset managers": ("asset_mgr_positions_long", "asset_mgr_positions_short", "asset_mgr_positions_spread"),
        "Leveraged money": ("lev_money_positions_long", "lev_money_positions_short", "lev_money_positions_spread"),
        "Other reportables": ("other_rept_positions_long", "other_rept_positions_short", "other_rept_positions_spread"),
        "Non-reportables": ("nonrept_positions_long_all", "nonrept_positions_short_all", None),
    },
    DISAGGREGATED_DATASET: {
        "Producers / merchants": ("prod_merc_positions_long", "prod_merc_positions_short", None),
        "Swap dealers": ("swap_positions_long_all", "swap__positions_short_all", "swap__positions_spread_all"),
        "Managed money": ("m_money_positions_long_all", "m_money_positions_short_all", "m_money_positions_spread"),
        "Other reportables": ("other_rept_positions_long", "other_rept_positions_short", "other_rept_positions_spread"),
        "Non-reportables": ("nonrept_positions_long_all", "nonrept_positions_short_all", None),
    },
}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _report_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _percentile(value: float, history: list[float]) -> float | None:
    if len(history) < MIN_HISTORY_FOR_STATS:
        return None
    below = sum(item < value for item in history)
    equal = sum(item == value for item in history)
    return (below + 0.5 * equal) / len(history) * 100.0


def _z_score(value: float, history: list[float]) -> float | None:
    if len(history) < MIN_HISTORY_FOR_STATS:
        return None
    mean = sum(history) / len(history)
    variance = sum((item - mean) ** 2 for item in history) / max(1, len(history) - 1)
    deviation = math.sqrt(variance)
    return (value - mean) / deviation if deviation > 0 else None


def _positions(row: dict[str, Any], dataset_id: str) -> dict[str, dict[str, float | None]]:
    output = {}
    for label, field_names in PARTICIPANT_FIELDS[dataset_id].items():
        long_field, short_field, spread_field = field_names
        long = _number(row.get(long_field))
        short = _number(row.get(short_field))
        spread = _number(row.get(spread_field)) if spread_field else None
        if long is None and short is None:
            continue
        output[label] = {
            "long": long,
            "short": short,
            "spread": spread,
            "net": (long or 0.0) - (short or 0.0),
        }
    return output


def _direction(net_pct_oi: float | None) -> str:
    if net_pct_oi is None or abs(net_pct_oi) < NEUTRAL_NET_THRESHOLD_PP:
        return "próxima de neutra"
    return "líquida comprada" if net_pct_oi > 0 else "líquida vendida"


def _flow_interpretation(
    change_long: float | None,
    change_short: float | None,
    change_pp: float | None,
) -> tuple[str, str]:
    if change_pp is None:
        return "Sem relatório anterior para comparar o fluxo.", "sem_base"

    if change_long is None or change_short is None:
        movement = "avançou" if change_pp > 0 else "recuou" if change_pp < 0 else "ficou estável"
        return f"Saldo líquido {movement} {abs(change_pp):.2f} p.p.; decomposição long/short indisponível.", "mudança_liquida"

    long_action = (
        "aumentaram posições compradas" if change_long > 0
        else "reduziram posições compradas" if change_long < 0
        else "mantiveram posições compradas"
    )
    short_action = (
        "aumentaram posições vendidas" if change_short > 0
        else "reduziram posições vendidas" if change_short < 0
        else "mantiveram posições vendidas"
    )
    net_movement = "avançou" if change_pp > 0 else "recuou" if change_pp < 0 else "ficou estável"
    if change_pp > 0:
        flow_state = "saldo_comprador_ampliando"
    elif change_pp < 0:
        flow_state = "saldo_vendedor_ampliando"
    else:
        flow_state = "saldo_sem_alteracao"
    text = (
        f"Longs {long_action}; shorts {short_action}. "
        f"Saldo líquido {net_movement} {abs(change_pp):.2f} p.p."
    )
    return text, flow_state


def _crowding_interpretation(net_pct_oi: float, percentile: float | None) -> str:
    if percentile is None:
        return "Histórico ainda insuficiente para classificar concentração."
    if percentile >= 90:
        if net_pct_oi > NEUTRAL_NET_THRESHOLD_PP:
            return "Saldo comprado em faixa historicamente alta; concentração pode ampliar a sensibilidade a uma reversão, sem antecipá-la."
        if net_pct_oi < -NEUTRAL_NET_THRESHOLD_PP:
            return "Saldo está no extremo superior da série, mas continua líquido vendido."
        return "Saldo próximo de neutro, embora no extremo superior da própria série."
    if percentile <= 10:
        if net_pct_oi < -NEUTRAL_NET_THRESHOLD_PP:
            return "Saldo vendido em faixa historicamente alta; concentração pode ampliar a sensibilidade a uma reversão, sem antecipá-la."
        if net_pct_oi > NEUTRAL_NET_THRESHOLD_PP:
            return "Saldo está no extremo inferior da série, mas continua líquido comprado."
        return "Saldo próximo de neutro, embora no extremo inferior da própria série."
    return "Posicionamento dentro da faixa histórica intermediária."


def _market_group_reading(dataset_id: str, categories: list[dict[str, Any]]) -> str:
    by_name = {category["name"]: category for category in categories}
    if dataset_id == TFF_DATASET:
        first = by_name.get("Asset managers")
        second = by_name.get("Leveraged money")
        if not first or not second:
            return "Amostra insuficiente para comparar Asset Managers e Leveraged Money."
        first_direction = _direction(first.get("net_pct_oi"))
        second_direction = _direction(second.get("net_pct_oi"))
        if first_direction != "próxima de neutra" and second_direction != "próxima de neutra" and first_direction != second_direction:
            return (
                "Divergência de exposição: Asset Managers estão "
                f"{first_direction} e Leveraged Money estão {second_direction}."
            )
        first_change = first.get("change_pp")
        second_change = second.get("change_pp")
        if first_change is not None and second_change is not None and first_change * second_change < 0:
            return "Os saldos recentes de Asset Managers e Leveraged Money caminharam em direções opostas."
        if first_direction == second_direction and first_direction != "próxima de neutra":
            return f"Asset Managers e Leveraged Money estão ambos {first_direction}; isso mostra alinhamento de posição, não confirmação de preço."
        return "Asset Managers e Leveraged Money não exibem alinhamento direcional claro nesta leitura."

    managed = by_name.get("Managed money")
    producers = by_name.get("Producers / merchants")
    if managed and producers:
        return (
            f"Managed Money está { _direction(managed.get('net_pct_oi')) }; "
            f"Produtores/comerciantes estão { _direction(producers.get('net_pct_oi')) }. "
            "São grupos com funções distintas; o contraste não é classificado como divergência de sinal."
        )
    return "Amostra insuficiente para uma leitura cruzada dos grupos deste contrato."


def _market_interpretation(market: dict[str, Any]) -> str:
    categories = market.get("categories") or []
    preferred = ("Leveraged money", "Managed money", "Asset managers", "Producers / merchants")
    lead = next((item for name in preferred for item in categories if item["name"] == name), None)
    if lead is None and categories:
        lead = categories[0]
    if lead is None:
        return "Sem categorias de participantes válidas para interpretar este contrato."

    position = _direction(lead.get("net_pct_oi"))
    parts = [
        f"{lead['name']}: {position} ({lead.get('net_pct_oi', 0):+.1f}% do open interest).",
        lead.get("flow_interpretation", "Sem decomposição de fluxo."),
        lead.get("crowding_interpretation", "Histórico insuficiente."),
        market.get("group_reading", ""),
    ]
    if market.get("mapping_note"):
        parts.append(market["mapping_note"])
    return " ".join(part for part in parts if part)


def _class_summaries(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for market in markets:
        if market.get("covered"):
            grouped.setdefault(market["asset_class"], []).append(market)

    summaries = []
    for asset_class, class_markets in sorted(grouped.items()):
        categories = [category for market in class_markets for category in market.get("categories") or []]
        long_count = sum(category.get("net_pct_oi", 0) > NEUTRAL_NET_THRESHOLD_PP for category in categories)
        short_count = sum(category.get("net_pct_oi", 0) < -NEUTRAL_NET_THRESHOLD_PP for category in categories)
        neutral_count = len(categories) - long_count - short_count
        increasing_count = sum((category.get("change_pp") or 0) > 0 for category in categories)
        decreasing_count = sum((category.get("change_pp") or 0) < 0 for category in categories)
        extreme_count = sum(bool(category.get("alerts")) for category in categories)
        summaries.append({
            "asset_class": asset_class,
            "covered_assets": len(class_markets),
            "participant_records": len(categories),
            "net_long_records": long_count,
            "net_short_records": short_count,
            "near_neutral_records": neutral_count,
            "increasing_net_records": increasing_count,
            "decreasing_net_records": decreasing_count,
            "alert_records": extreme_count,
            "reading": (
                f"{len(class_markets)} contratos cobertos; entre {len(categories)} combinações ativo/participante, "
                f"{long_count} estão líquidas compradas, {short_count} vendidas e {neutral_count} próximas de neutras. "
                f"Desde o relatório anterior, o saldo avançou em {increasing_count} e recuou em {decreasing_count}; "
                f"{extreme_count} registros têm alerta estatístico. Contagens descritivas, sem ponderação entre contratos."
            ),
        })
    return summaries


def _overall_interpretation(markets: list[dict[str, Any]], latest_report_date: str | None) -> str:
    covered = [market for market in markets if market.get("covered")]
    categories = [category for market in covered for category in market.get("categories") or []]
    if not categories:
        return "Ainda não há categorias de posicionamento válidas para uma síntese."
    long_count = sum(category.get("net_pct_oi", 0) > NEUTRAL_NET_THRESHOLD_PP for category in categories)
    short_count = sum(category.get("net_pct_oi", 0) < -NEUTRAL_NET_THRESHOLD_PP for category in categories)
    neutral_count = len(categories) - long_count - short_count
    rising = sum((category.get("change_pp") or 0) > 0 for category in categories)
    falling = sum((category.get("change_pp") or 0) < 0 for category in categories)
    alert_count = sum(bool(category.get("alerts")) for category in categories)
    return (
        f"Relatório-base de {latest_report_date or 'data indisponível'}: {len(covered)} contratos com dados e "
        f"{len(categories)} combinações ativo/participante. Há {long_count} saldos líquidos comprados, "
        f"{short_count} vendidos e {neutral_count} próximos de neutros; o saldo avançou em {rising} registros e "
        f"recuou em {falling}. Foram encontrados {alert_count} registros com extremos ou variações incomuns. "
        "Esta é uma contagem não ponderada entre contratos; leia os instrumentos e participantes separadamente, "
        "sem tratá-la como consenso direcional do mercado."
    )


def _select_fields(dataset_id: str) -> str:
    position_fields = TFF_POSITION_FIELDS if dataset_id == TFF_DATASET else DISAGG_POSITION_FIELDS
    return ",".join((*COMMON_FIELDS, *position_fields))


def _fetch_dataset(
    dataset_id: str,
    codes: list[str],
    *,
    history_limit: int,
    timeout: float,
    session: Any,
) -> list[dict[str, Any]]:
    if not codes:
        return []
    quoted_codes = ",".join(f"'{code}'" for code in sorted(set(codes)))
    params = {
        "$select": _select_fields(dataset_id),
        "$where": f"futonly_or_combined = 'Combined' AND cftc_contract_market_code in ({quoted_codes})",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": min(max(1, len(set(codes)) * int(history_limit)), 50000),
    }
    response = session.get(
        CFTC_API.format(dataset_id=dataset_id),
        params=params,
        headers={"Accept": "application/json", "User-Agent": "TTS-Dashboard/1.0 CFTC-COT market research"},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError("CFTC respondeu em formato inesperado.")
    return [row for row in payload if isinstance(row, dict)]


def fetch_cftc_history(
    *,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
    timeout: float = 18.0,
    session: Any = requests,
) -> dict[str, Any]:
    """Fetch combined futures-and-options COT history in two bounded requests."""
    grouped = {
        dataset_id: [market.code for market in CFTC_MARKETS if market.dataset_id == dataset_id]
        for dataset_id in (TFF_DATASET, DISAGGREGATED_DATASET)
    }
    rows_by_dataset: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    for dataset_id, codes in grouped.items():
        try:
            rows_by_dataset[dataset_id] = _fetch_dataset(
                dataset_id, codes, history_limit=history_limit, timeout=timeout, session=session,
            )
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            errors[dataset_id] = f"Falha na coleta CFTC{f' (HTTP {status})' if status else f' ({type(exc).__name__})'}."
            rows_by_dataset[dataset_id] = []
    return {
        "rows_by_dataset": rows_by_dataset,
        "errors": errors,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "CFTC Public Reporting Environment · COT Combined",
    }


def _category_history(rows: list[dict[str, Any]], dataset_id: str, open_interest_key: str) -> dict[str, list[dict[str, Any]]]:
    output = {name: [] for name in PARTICIPANT_FIELDS[dataset_id]}
    for row in rows:
        report_day = _report_date(row.get("report_date_as_yyyy_mm_dd"))
        open_interest = _number(row.get(open_interest_key))
        if report_day is None or open_interest is None or open_interest <= 0:
            continue
        for name, values in _positions(row, dataset_id).items():
            net = _number(values.get("net"))
            if net is None:
                continue
            output[name].append({
                "date": report_day.isoformat(),
                "net": net,
                "net_pct_oi": net / open_interest * 100.0,
                "long": values.get("long"),
                "short": values.get("short"),
                "spread": values.get("spread"),
                "open_interest": open_interest,
            })
    for series in output.values():
        series.sort(key=lambda item: item["date"])
    return output


def _market_payload(market: CFTCMarket, rows: list[dict[str, Any]]) -> dict[str, Any]:
    cleaned: dict[str, dict[str, Any]] = {}
    for row in rows:
        report_day = _report_date(row.get("report_date_as_yyyy_mm_dd"))
        if report_day is None or str(row.get("futonly_or_combined") or "").casefold() != "combined":
            continue
        code = str(row.get("cftc_contract_market_code") or "").strip()
        if code != market.code:
            continue
        cleaned[report_day.isoformat()] = row

    ordered_rows = [cleaned[key] for key in sorted(cleaned)]
    if not ordered_rows:
        return {
            "asset": market.asset,
            "asset_class": market.asset_class,
            "dataset_id": market.dataset_id,
            "contract_code": market.code,
            "contract": market.contract,
            "mapping_note": market.mapping_note,
            "covered": False,
            "history": [],
            "categories": [],
        }

    current = ordered_rows[-1]
    report_day = _report_date(current.get("report_date_as_yyyy_mm_dd"))
    open_interest = _number(current.get("open_interest_all"))
    current_positions = _positions(current, market.dataset_id)
    category_series = _category_history(ordered_rows, market.dataset_id, "open_interest_all")
    categories = []
    for category, values in category_series.items():
        if not values:
            continue
        current_series = values[-1]
        prior_series = values[-2] if len(values) > 1 else None
        baseline = values[:-1]
        net_pct_oi = float(current_series["net_pct_oi"])
        change_pp = net_pct_oi - float(prior_series["net_pct_oi"]) if prior_series else None
        current_position = current_positions.get(category, {})
        change_long = (
            float(current_position["long"]) - float(prior_series["long"])
            if prior_series and current_position.get("long") is not None and prior_series.get("long") is not None
            else None
        )
        change_short = (
            float(current_position["short"]) - float(prior_series["short"])
            if prior_series and current_position.get("short") is not None and prior_series.get("short") is not None
            else None
        )
        change_spread = (
            float(current_position["spread"]) - float(prior_series["spread"])
            if prior_series and current_position.get("spread") is not None and prior_series.get("spread") is not None
            else None
        )
        changes = [float(values[index]["net_pct_oi"]) - float(values[index - 1]["net_pct_oi"]) for index in range(1, len(values) - 1)]
        change_z = _z_score(change_pp, changes) if change_pp is not None else None
        percentile = _percentile(net_pct_oi, [float(item["net_pct_oi"]) for item in baseline])
        flow_interpretation, flow_state = _flow_interpretation(change_long, change_short, change_pp)
        crowding_interpretation = _crowding_interpretation(net_pct_oi, percentile)
        reading = (
            f"Posição { _direction(net_pct_oi) } em {net_pct_oi:+.1f}% do OI. "
            f"{flow_interpretation} {crowding_interpretation}"
        )

        alerts = []
        if percentile is not None and percentile >= 90:
            alerts.append("Posição no extremo superior histórico")
        elif percentile is not None and percentile <= 10:
            alerts.append("Posição no extremo inferior histórico")
        if change_z is not None and abs(change_z) >= 2.0:
            alerts.append("Variação atípica entre relatórios")
        categories.append({
            "name": category,
            "long": _number(current_position.get("long")),
            "short": _number(current_position.get("short")),
            "spread": _number(current_position.get("spread")),
            "net": float(current_series["net"]),
            "net_pct_oi": net_pct_oi,
            "change_net": float(current_series["net"] - float(prior_series["net"])) if prior_series else None,
            "change_pp": change_pp,
            "change_long": change_long,
            "change_short": change_short,
            "change_spread": change_spread,
            "percentile": percentile,
            "z_score": _z_score(net_pct_oi, [float(item["net_pct_oi"]) for item in baseline]),
            "change_z_score": change_z,
            "history_count": len(baseline),
            "flow_state": flow_state,
            "flow_interpretation": flow_interpretation,
            "crowding_interpretation": crowding_interpretation,
            "reading": reading,
            "alerts": alerts,
            "history": values[-DEFAULT_HISTORY_LIMIT:],
        })

    market_payload = {
        "asset": market.asset,
        "asset_class": market.asset_class,
        "dataset_id": market.dataset_id,
        "contract_code": market.code,
        "contract": str(current.get("market_and_exchange_names") or market.contract),
        "mapping_note": market.mapping_note,
        "covered": True,
        "report_date": report_day.isoformat() if report_day else None,
        "open_interest": open_interest,
        "contract_units": current.get("contract_units"),
        "history_count": len(ordered_rows),
        "categories": categories,
    }
    market_payload["group_reading"] = _market_group_reading(market.dataset_id, categories)
    market_payload["market_interpretation"] = _market_interpretation(market_payload)
    return market_payload


def build_cot_dashboard(raw: dict[str, Any]) -> dict[str, Any]:
    rows_by_dataset = raw.get("rows_by_dataset") if isinstance(raw, dict) else {}
    rows_by_dataset = rows_by_dataset if isinstance(rows_by_dataset, dict) else {}
    markets = [
        _market_payload(market, rows_by_dataset.get(market.dataset_id) or [])
        for market in CFTC_MARKETS
    ]
    covered = [market for market in markets if market.get("covered")]
    alerts = []
    for market in covered:
        for category in market.get("categories") or []:
            for alert_type in category.get("alerts") or []:
                alerts.append({
                    "asset": market["asset"],
                    "asset_class": market["asset_class"],
                    "category": category["name"],
                    "alert": alert_type,
                    "report_date": market.get("report_date"),
                    "net_pct_oi": category.get("net_pct_oi"),
                    "change_pp": category.get("change_pp"),
                    "flow_interpretation": category.get("flow_interpretation"),
                    "percentile": category.get("percentile"),
                    "reading": category.get("reading"),
                    "market_interpretation": market.get("market_interpretation"),
                })
    latest_report_date = max((market.get("report_date") for market in covered if market.get("report_date")), default=None)
    return {
        "source": raw.get("source") or "CFTC Public Reporting Environment · COT Combined",
        "captured_at": raw.get("captured_at"),
        "errors": raw.get("errors") or {},
        "markets": markets,
        "covered_count": len(covered),
        "mapped_count": len(CFTC_MARKETS),
        "latest_report_date": latest_report_date,
        "alerts": alerts,
        "class_summaries": _class_summaries(markets),
        "overall_interpretation": _overall_interpretation(markets, latest_report_date),
    }
