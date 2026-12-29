"""Streamlit view for official BLS data, kept separate from the FRED regime score."""

from __future__ import annotations

from typing import Any

import streamlit as st

from execution.bls_macro_data import build_bls_snapshot, fetch_bls_series


@st.cache_data(ttl=6 * 60 * 60, show_spinner=False)
def _load_bls_snapshot() -> dict[str, Any]:
    return build_bls_snapshot(fetch_bls_series())


def _format_number(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _format_level(row: dict[str, Any]) -> str:
    value = row.get("latest")
    if value is None:
        return "—"
    kind = row.get("change_kind")
    if kind == "percentage_points":
        return f"{_format_number(value)}%"
    if kind == "level_thousands":
        return f"{_format_number(value, 0)} mil"
    if row.get("unit") == "US$/hora":
        return f"US$ {_format_number(value)}"
    return _format_number(value)


def _format_change(value: float | None, kind: str) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    suffix = " p.p." if kind == "percentage_points" else " mil" if kind == "level_thousands" else "%"
    return f"{sign}{_format_number(value)}{suffix}"


def _render_history_chart(row: dict[str, Any]) -> None:
    import plotly.graph_objects as go

    observations = row.get("observations") or []
    if not observations:
        st.info("Não há histórico disponível para esta série.")
        return
    figure = go.Figure(
        go.Scatter(
            x=[item["date"] for item in observations],
            y=[item["value"] for item in observations],
            mode="lines",
            line={"color": "#42D6A4", "width": 2},
            hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>",
        )
    )
    figure.update_layout(
        height=290,
        margin={"l": 8, "r": 12, "t": 18, "b": 8},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": "#C7D2E0", "size": 11},
        xaxis={"title": None, "gridcolor": "rgba(148,163,184,.12)"},
        yaxis={"title": row.get("unit", ""), "gridcolor": "rgba(148,163,184,.12)"},
        showlegend=False,
    )
    st.plotly_chart(figure, use_container_width=True, config={"displayModeBar": False})


def render_bls_macro_panel() -> None:
    """Render an explicitly requested BLS refresh without changing macro calculations."""
    with st.expander("BLS · conferência oficial de inflação e emprego", expanded=False):
        st.caption(
            "Séries mensais oficiais dos EUA. Esta conferência é independente e não altera o score do Monitor Macro baseado no FRED."
        )
        if st.button("Carregar / atualizar BLS", key="macro_bls_refresh"):
            _load_bls_snapshot.clear()
            try:
                with st.spinner("Consultando as séries do BLS..."):
                    st.session_state["macro_bls_snapshot"] = _load_bls_snapshot()
                st.session_state.pop("macro_bls_error", None)
            except Exception as exc:
                st.session_state["macro_bls_error"] = str(exc)

        snapshot = st.session_state.get("macro_bls_snapshot")
        error = st.session_state.get("macro_bls_error")
        if error:
            if snapshot:
                st.warning(f"A consulta atual falhou ({error}); exibindo a última resposta guardada na sessão.")
            else:
                st.warning(f"Não foi possível carregar o BLS: {error}")
        if not snapshot:
            st.info("Clique em “Carregar / atualizar BLS” para consultar as séries oficiais.")
            return

        display_rows = []
        for row in snapshot.get("series", []):
            display_rows.append({
                "Indicador": row["name"],
                "Período": row["period"],
                "Valor": _format_level(row),
                "Variação mensal": _format_change(row.get("month_change"), row["change_kind"]),
                "Variação em 12 meses": _format_change(row.get("year_change"), row["change_kind"]),
            })
        st.dataframe(display_rows, use_container_width=True, hide_index=True)

        rows = snapshot.get("series", [])
        if rows:
            selected_id = st.selectbox(
                "Histórico da série",
                options=[row["series_id"] for row in rows],
                format_func=lambda series_id: next(row["name"] for row in rows if row["series_id"] == series_id),
                key="macro_bls_history_series",
            )
            selected = next(row for row in rows if row["series_id"] == selected_id)
            _render_history_chart(selected)

        missing = snapshot.get("missing_series") or []
        if missing:
            st.caption(f"Séries sem observação válida nesta resposta: {', '.join(missing)}.")
        st.caption(
            f"Fonte: U.S. Bureau of Labor Statistics · frequência mensal · consulta em lote sem chave de API · "
            f"resposta consultada em {snapshot.get('captured_at', 'horário indisponível')}."
        )
