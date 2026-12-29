"""On-demand SEC disclosure and annual facts panel for Market Report."""

from __future__ import annotations

import os
from typing import Any

import streamlit as st

from execution.sec_company_data import fetch_sec_company_data


@st.cache_data(ttl=24 * 60 * 60, show_spinner=False)
def _load_sec_company_data() -> dict[str, Any]:
    user_agent = str(st.secrets.get("SEC_USER_AGENT", "") or os.getenv("SEC_USER_AGENT", ""))
    return fetch_sec_company_data(user_agent)


def _money_label(value: float | None) -> str:
    if value is None:
        return "—"
    abs_value = abs(value)
    divisor, suffix = (1e12, "tri") if abs_value >= 1e12 else (1e9, "bi") if abs_value >= 1e9 else (1e6, "mi")
    scaled = value / divisor
    label = f"{scaled:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"US$ {label} {suffix}"


def _metric_cell(metrics: dict[str, Any], key: str) -> str:
    metric = metrics.get(key)
    if not isinstance(metric, dict):
        return "—"
    value = _money_label(metric.get("value_usd"))
    change = metric.get("change_yoy_pct")
    if change is None:
        return value
    return f"{value} ({float(change):+.1f}%)"


def render_sec_company_panel() -> None:
    with st.expander("SEC · filings e fundamentos anuais das 7 Magníficas", expanded=False):
        st.caption("Dados reportados em filings oficiais. Não são cotações ao vivo nem entram automaticamente em scores ou sinais.")
        if st.button("Consultar EDGAR", key="sec_mega_caps_refresh"):
            _load_sec_company_data.clear()
            try:
                with st.spinner("Consultando EDGAR e demonstrativos anuais..."):
                    st.session_state["sec_company_snapshot"] = _load_sec_company_data()
                st.session_state.pop("sec_company_error", None)
            except Exception as exc:
                st.session_state["sec_company_error"] = str(exc)

        snapshot = st.session_state.get("sec_company_snapshot")
        error = st.session_state.get("sec_company_error")
        if error:
            st.warning(f"Consulta SEC indisponível: {error}")
        if not snapshot:
            st.info(
                "Para habilitar, configure `SEC_USER_AGENT` em Streamlit Secrets com nome do app e e-mail de contato, "
                "por exemplo: `Terminal TTS/1.0 contato: voce@dominio.com`."
            )
            return

        if snapshot.get("status") == "partial":
            st.warning(f"Cobertura parcial nesta consulta: {len(snapshot.get('errors') or [])} empresa(s) sem resposta.")
        rows = []
        for company in snapshot.get("companies", []):
            facts = company.get("annual_facts") or {}
            rows.append({
                "Empresa": company["name"],
                "Receita anual": _metric_cell(facts, "revenue"),
                "Lucro líquido": _metric_cell(facts, "net_income"),
                "Fluxo operacional": _metric_cell(facts, "operating_cash_flow"),
                "Ativos": _metric_cell(facts, "assets"),
            })
        if rows:
            st.dataframe(rows, use_container_width=True, hide_index=True)

        filing_rows = [
            {"company": company["name"], **filing}
            for company in snapshot.get("companies", [])
            for filing in company.get("filings", [])
        ]
        if filing_rows:
            st.markdown("**Filings recentes**")
            for filing in filing_rows:
                label = f"{filing['company']} · {filing['form']} · {filing['filing_date']}"
                if filing.get("url"):
                    st.markdown(f"[{label}]({filing['url']})")
                else:
                    st.caption(label)
        if snapshot.get("errors"):
            st.caption("Falhas por empresa: " + ", ".join(snapshot["errors"]))
        st.caption("Fonte SEC EDGAR · consulta sob demanda · cache de 24 horas · fundamentos anuais conforme filings disponíveis.")
