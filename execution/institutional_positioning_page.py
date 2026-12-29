"""Streamlit page for CFTC Commitments of Traders positioning."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from execution.institutional_positioning import (
    CFTC_MARKETS,
    build_cot_dashboard,
    fetch_cftc_history,
)


LOCAL_TZ = ZoneInfo("America/Sao_Paulo")


@st.cache_data(ttl=900, show_spinner=False)
def _load_positioning() -> dict:
    return build_cot_dashboard(fetch_cftc_history())


def _fmt_number(value: object, digits: int = 1) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):+,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _radar_rows(markets: list[dict]) -> list[dict]:
    rows = []
    for market in markets:
        if not market.get("covered"):
            continue
        for category in market.get("categories") or []:
            rows.append({
                "Ativo": market["asset"],
                "Classe": market["asset_class"],
                "Participante": category["name"],
                "Líquido (% OI)": category.get("net_pct_oi"),
                "Mudança vs. relatório anterior (p.p.)": category.get("change_pp"),
                "Mudança de longs (contr.)": category.get("change_long"),
                "Mudança de shorts (contr.)": category.get("change_short"),
                "Percentil histórico": category.get("percentile"),
                "Relatórios na base": category.get("history_count", 0),
                "Decomposição do fluxo": category.get("flow_interpretation", ""),
                "Concentração": category.get("crowding_interpretation", ""),
                "Alerta": ", ".join(category.get("alerts") or []) or "—",
            })
    return rows


def pagina_posicionamento_institucional() -> None:
    st.title("Posicionamento Institucional")
    st.caption(
        "Compromissos agregados de futuros e opções reportados à CFTC. "
        "É contexto de posicionamento, não cotação ao vivo nem sinal operacional."
    )

    refresh_col, source_col = st.columns([1, 4])
    with refresh_col:
        if st.button("↻ Atualizar COT", key="refresh_institutional_cot"):
            _load_positioning.clear()
    with source_col:
        st.caption("Fonte pública oficial: CFTC · Combined futures and options · cache de 15 min")

    try:
        with st.spinner("Consultando os relatórios públicos da CFTC..."):
            data = _load_positioning()
    except Exception as exc:
        st.error(f"Não foi possível carregar o posicionamento CFTC nesta sessão ({type(exc).__name__}).")
        return

    markets = data.get("markets") or []
    covered = [market for market in markets if market.get("covered")]
    report_date = data.get("latest_report_date") or "indisponível"
    captured_at = data.get("captured_at")
    if captured_at:
        try:
            captured = datetime.fromisoformat(captured_at).astimezone(LOCAL_TZ).strftime("%d/%m/%Y %H:%M BRT")
        except (TypeError, ValueError):
            captured = "indisponível"
    else:
        captured = "indisponível"

    metric_cols = st.columns(4)
    metric_cols[0].metric("Contratos cobertos", f"{len(covered)} / {data.get('mapped_count', 0)}")
    metric_cols[1].metric("Último relatório COT", report_date)
    metric_cols[2].metric("Alertas contextuais", str(len(data.get("alerts") or [])))
    metric_cols[3].metric("Consulta realizada", captured)

    errors = data.get("errors") or {}
    if errors:
        st.warning("Uma ou mais famílias CFTC não responderam; a tabela identifica quais mercados ficaram sem cobertura.")

    st.subheader("Leitura geral")
    st.info(data.get("overall_interpretation") or "Síntese indisponível.")
    st.caption(
        "A síntese conta registros sem ponderá-los entre ativos. Ela descreve o posicionamento publicado, "
        "não confirma a direção atual das cotações."
    )

    intelligence_tab, radar_tab, history_tab, coverage_tab = st.tabs([
        "Inteligência de mercado", "Radar detalhado", "Histórico", "Cobertura e método",
    ])

    with intelligence_tab:
        st.subheader("Leitura por classe")
        class_summaries = data.get("class_summaries") or []
        if class_summaries:
            class_frame = pd.DataFrame(class_summaries).rename(columns={
                "asset_class": "Classe",
                "covered_assets": "Contratos cobertos",
                "participant_records": "Registros de participantes",
                "net_long_records": "Líquidos comprados",
                "net_short_records": "Líquidos vendidos",
                "near_neutral_records": "Próximos de neutro",
                "increasing_net_records": "Saldo avançou",
                "decreasing_net_records": "Saldo recuou",
                "alert_records": "Alertas estatísticos",
                "reading": "Interpretação descritiva",
            })
            st.dataframe(class_frame, use_container_width=True, hide_index=True)
        else:
            st.info("Sem contratos cobertos para sintetizar por classe.")

        st.subheader("Interpretação por ativo")
        class_filter = st.selectbox(
            "Classe para detalhar",
            ["Todas"] + sorted({market["asset_class"] for market in covered}),
            key="cot_intelligence_class",
        )
        narrative_markets = [
            market for market in covered
            if class_filter == "Todas" or market["asset_class"] == class_filter
        ]
        for market in narrative_markets:
            title = f"{market['asset']} · relatório {market.get('report_date') or 'sem data'}"
            with st.expander(title):
                st.write(market.get("market_interpretation") or "Interpretação indisponível.")
                details = [{
                    "Participante": category["name"],
                    "Posição": category.get("net_pct_oi"),
                    "Mudança (p.p.)": category.get("change_pp"),
                    "Percentil": category.get("percentile"),
                    "Fluxo": category.get("flow_interpretation"),
                    "Leitura histórica": category.get("crowding_interpretation"),
                } for category in market.get("categories") or []]
                if details:
                    st.dataframe(
                        pd.DataFrame(details),
                        use_container_width=True,
                        hide_index=True,
                        column_config={
                            "Posição": st.column_config.NumberColumn(format="%+.1f%%"),
                            "Mudança (p.p.)": st.column_config.NumberColumn(format="%+.2f"),
                            "Percentil": st.column_config.NumberColumn(format="%.0f"),
                        },
                    )
                st.caption(f"{market.get('mapping_note', '')} Data-base: {market.get('report_date') or 'indisponível'}.")

    with radar_tab:
        filters = st.columns([1, 1])
        classes = sorted({market["asset_class"] for market in markets})
        selected_classes = filters[0].multiselect("Classes", classes, default=classes, key="cot_classes")
        filtered_markets = [market for market in markets if market["asset_class"] in selected_classes]
        available_assets = [market["asset"] for market in filtered_markets if market.get("covered")]
        selected_assets = filters[1].multiselect("Ativos cobertos", available_assets, default=available_assets, key="cot_assets")
        filtered_markets = [market for market in filtered_markets if market.get("covered") and market["asset"] in selected_assets]

        rows = _radar_rows(filtered_markets)
        if rows:
            frame = pd.DataFrame(rows)
            frame = frame.sort_values(["Classe", "Ativo", "Participante"], kind="stable")
            st.dataframe(
                frame,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Líquido (% OI)": st.column_config.NumberColumn(format="%+.1f%%"),
                    "Mudança vs. relatório anterior (p.p.)": st.column_config.NumberColumn(format="%+.2f"),
                    "Mudança de longs (contr.)": st.column_config.NumberColumn(format="%+.0f"),
                    "Mudança de shorts (contr.)": st.column_config.NumberColumn(format="%+.0f"),
                    "Percentil histórico": st.column_config.NumberColumn(format="%.0f"),
                },
            )
            st.download_button(
                "Baixar tabela CSV",
                frame.to_csv(index=False).encode("utf-8-sig"),
                file_name="posicionamento_cftc.csv",
                mime="text/csv",
                key="download_cot_csv",
            )
        else:
            st.info("Nenhum mercado coberto corresponde aos filtros selecionados.")

        alerts = [
            alert for alert in (data.get("alerts") or [])
            if alert.get("asset") in selected_assets
            and alert.get("asset_class") in selected_classes
        ]
        st.subheader("Pontos fora do comportamento recente")
        if alerts:
            alert_frame = pd.DataFrame(alerts).rename(columns={
                "asset": "Ativo", "category": "Participante", "alert": "Contexto",
                "report_date": "Relatório", "net_pct_oi": "Líquido (% OI)",
                "change_pp": "Mudança (p.p.)", "flow_interpretation": "Decomposição do fluxo",
                "percentile": "Percentil", "reading": "Leitura", "market_interpretation": "Leitura do ativo",
            })
            st.dataframe(alert_frame, use_container_width=True, hide_index=True)
            st.caption("Extremos e mudanças incomuns descrevem posicionamento agregado; não indicam reversão nem direção futura por si sós.")
        else:
            st.info("Sem extremos estatísticos ou mudanças incomuns detectados na amostra disponível.")

    with history_tab:
        historical_markets = [market for market in covered if market.get("categories")]
        if not historical_markets:
            st.info("Ainda não há histórico COT disponível para desenhar as séries.")
        else:
            asset = st.selectbox("Contrato", [market["asset"] for market in historical_markets], key="cot_history_asset")
            market = next(item for item in historical_markets if item["asset"] == asset)
            categories = market.get("categories") or []
            selected_categories = st.multiselect(
                "Participantes",
                [category["name"] for category in categories],
                default=[category["name"] for category in categories[:3]],
                key="cot_history_categories",
            )
            figure = go.Figure()
            for category in categories:
                if category["name"] not in selected_categories:
                    continue
                history = category.get("history") or []
                if not history:
                    continue
                figure.add_trace(go.Scatter(
                    x=[item["date"] for item in history],
                    y=[item["net_pct_oi"] for item in history],
                    mode="lines",
                    name=category["name"],
                    hovertemplate="%{x}<br>Líquido: %{y:.1f}% do OI<extra>%{fullData.name}</extra>",
                ))
            figure.add_hline(y=0, line_color="rgba(190,200,215,.45)", line_dash="dot")
            figure.update_layout(
                template="plotly_dark",
                height=460,
                margin=dict(l=16, r=16, t=30, b=16),
                xaxis_title="Data do relatório CFTC",
                yaxis_title="Posição líquida como % do open interest",
                legend_title="Participante",
                hovermode="x unified",
            )
            st.plotly_chart(figure, use_container_width=True, config={"displaylogo": False})
            st.caption(f"Contrato de referência: {market.get('contract')}. {market.get('mapping_note')}")

    with coverage_tab:
        coverage_rows = []
        for market in markets:
            coverage_rows.append({
                "Ativo / referência": market["asset"],
                "Classe": market["asset_class"],
                "Cobertura": "Disponível" if market.get("covered") else "Sem registro retornado",
                "Contrato reportado": market.get("contract") if market.get("covered") else "—",
                "Data do relatório": market.get("report_date") or "—",
                "Mapeamento / limite": market.get("mapping_note", ""),
            })
        st.dataframe(pd.DataFrame(coverage_rows), use_container_width=True, hide_index=True)
        st.markdown(
            """
            **Como ler**

            - **TFF:** dealers, gestores de ativos, leveraged money, outros reportáveis e não reportáveis.
            - **Disaggregated:** produtores/comerciantes, swap dealers, managed money, outros reportáveis e não reportáveis.
            - **Líquido (% OI):** posições long menos short divididas pelo open interest. A mudança compara relatórios consecutivos.
            - **Percentil e alertas:** só aparecem com pelo menos 52 observações históricas; são medidas descritivas, não probabilidades.
            - **Frequência:** relatório periódico da CFTC. A data de consulta não transforma o dado em tempo real.
            - **Limites:** futuros são referências dos respectivos contratos. O relatório agregado de opções usa posições equivalentes em futuros e não revela strikes, IV ou Greeks.

            Ações individuais, ETFs, IBOV, DI da B3 e a maioria das altcoins não têm nesta página um contrato CFTC diretamente equivalente. Não inferimos esses posicionamentos a partir de proxies.
            """
        )
        st.markdown(
            "Fontes: [CFTC COT Help](https://publicreporting.cftc.gov/stories/s/COT-Help/p2fg-u73y/) · "
            "[TFF Combined](https://publicreporting.cftc.gov/Commitments-of-Traders/TFF-Combined/yw9f-hn96/about_data) · "
            "[Disaggregated Combined](https://publicreporting.cftc.gov/Commitments-of-Traders/Disaggregated-Combined/kh3c-gbw2) · "
            "[Notas explicativas](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ExplanatoryNotes/index.htm)"
        )
