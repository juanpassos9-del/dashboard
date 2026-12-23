"""Deterministic, non-directional interpretation of an observed IV surface."""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def summarize_surface_change(deformation: dict | None) -> dict[str, Any] | None:
    if not deformation:
        return None
    x = np.asarray(deformation.get("x", []), dtype=float)
    z = np.asarray(deformation.get("z", []), dtype=float)
    if z.ndim != 2 or not x.size or not z.size:
        return None
    finite = np.isfinite(z)
    if finite.sum() < 12:
        return None

    def region(mask: np.ndarray) -> float | None:
        selected = z[:, mask] if mask.ndim == 1 else z[mask]
        values = selected[np.isfinite(selected)]
        return float(np.median(values)) if values.size >= 3 else None

    return {
        "median_pp": float(np.median(z[finite])),
        "positive_fraction": float(np.mean(z[finite] > 0)),
        "negative_fraction": float(np.mean(z[finite] < 0)),
        "atm_pp": region(np.abs(x) <= 0.03),
        "put_wing_pp": region(x <= -0.10),
        "call_wing_pp": region(x >= 0.10),
        "matched_cells": int(finite.sum()),
    }


def _fmt_pp(value: float | None) -> str:
    return "indisponível" if value is None else f"{value:+.2f} p.p."


def summarize_index_history(points: list, captured_at: str | None = None) -> dict[str, Any]:
    """Summarize hourly Deribit index points without filling missing observations."""
    from datetime import datetime, timezone

    clean: dict[int, float] = {}
    for point in points or []:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        try:
            timestamp, price = int(point[0]), float(point[1])
        except (TypeError, ValueError, OverflowError):
            continue
        if timestamp > 0 and math.isfinite(price) and price > 0:
            clean[timestamp] = price
    ordered = sorted(clean.items())
    result: dict[str, Any] = {"status": "INSUFFICIENT", "realized_vol": {}, "returns": {}}
    if len(ordered) < 2:
        return result

    try:
        captured_ms = int(datetime.fromisoformat(captured_at).timestamp() * 1000) if captured_at else int(datetime.now(timezone.utc).timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        captured_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    latest_ms = ordered[-1][0]
    age_seconds = max(0.0, (captured_ms - latest_ms) / 1000.0)
    result.update({"status": "STALE" if age_seconds > 7200 else "OK", "age_seconds": age_seconds,
                   "latest_timestamp_ms": latest_ms})

    hour_ms = 3_600_000
    prices = np.asarray([point[1] for point in ordered], dtype=float)
    timestamps = np.asarray([point[0] for point in ordered], dtype=np.int64)
    for label, hours in (("1D", 24), ("7D", 168), ("30D", 720)):
        count = hours + 1
        if len(prices) < count:
            continue
        window_ts, window_prices = timestamps[-count:], prices[-count:]
        if not np.all(np.abs(np.diff(window_ts) - hour_ms) <= 60_000):
            continue
        log_returns = np.diff(np.log(window_prices))
        if log_returns.size != hours or not np.all(np.isfinite(log_returns)):
            continue
        realized_vol = float(np.std(log_returns, ddof=1) * math.sqrt(24 * 365) * 100)
        price_return = float((window_prices[-1] / window_prices[0] - 1) * 100)
        result["realized_vol"][label] = {
            "annualized_pct": realized_vol,
            "observations": int(log_returns.size),
            "lookback_hours": hours,
        }
        result["returns"][label] = price_return
    return result


def _atm_iv_at_dte(skew_rows: list[dict], target_dte: float) -> float | None:
    rows = sorted(
        (row for row in skew_rows
         if isinstance(row.get("DTE"), (int, float)) and isinstance(row.get("ATM IV %"), (int, float))),
        key=lambda row: row["DTE"],
    )
    for row in rows:
        if abs(float(row["DTE"]) - target_dte) <= 0.05:
            return float(row["ATM IV %"])
    lower = [row for row in rows if row["DTE"] < target_dte]
    upper = [row for row in rows if row["DTE"] > target_dte]
    if not lower or not upper:
        return None
    left, right = lower[-1], upper[0]
    span = float(right["DTE"] - left["DTE"])
    if span <= 0:
        return None
    weight = (target_dte - float(left["DTE"])) / span
    return float(left["ATM IV %"] + weight * (right["ATM IV %"] - left["ATM IV %"]))


def build_decision_context(
    *,
    skew_rows: list[dict],
    market_history: dict | None,
    deformation: dict | None,
    coverage_complete: bool,
) -> dict[str, Any]:
    market_history = market_history or {}
    realized = market_history.get("realized_vol", {})
    returns = market_history.get("returns", {})
    history_ok = market_history.get("status") == "OK"
    comparisons = {}
    for horizon in ("7D", "30D"):
        rv = realized.get(horizon, {}).get("annualized_pct") if history_ok else None
        iv = _atm_iv_at_dte(skew_rows, 7 if horizon == "7D" else 30)
        if isinstance(iv, (int, float)) and isinstance(rv, (int, float)):
            difference = float(iv - rv)
            label = "IV acima da RV passada" if difference > 0 else "IV abaixo da RV passada" if difference < 0 else "IV igual à RV passada"
            comparisons[horizon] = {"iv_pct": float(iv), "rv_pct": float(rv), "difference_pp": difference, "label": label}
        else:
            comparisons[horizon] = None

    available_diffs = [comparisons[h]["difference_pp"] for h in ("7D", "30D") if comparisons[h] is not None]
    if not coverage_complete or len(available_diffs) < 2:
        vol_context = "SEM CONCLUSÃO"
        vol_detail = "É necessário ter cobertura válida da superfície e comparação IV/RV disponível nos dois horizontes, sem extrapolar vencimentos."
    elif all(value < 0 for value in available_diffs):
        vol_context = "INVESTIGAR VOL COMPRADA"
        vol_detail = "A IV atual está abaixo da volatilidade realizada passada em 7D e 30D. É uma hipótese retrospectiva para investigar; não demonstra que a volatilidade futura subirá."
    elif all(value > 0 for value in available_diffs):
        vol_context = "INVESTIGAR VOL VENDIDA COM CAUTELA"
        vol_detail = "A IV atual está acima da volatilidade realizada passada em 7D e 30D. Isso não prova sobrepreço futuro; eventos, risco de cauda e custos podem mudar a comparação."
    else:
        vol_context = "LEITURA MISTA"
        vol_detail = "A comparação de 7D e 30D não aponta para o mesmo lado; não classifico uma hipótese de compra ou venda de volatilidade."

    return_1d, return_7d = returns.get("1D"), returns.get("7D")
    if not history_ok or not isinstance(return_1d, (int, float)) or not isinstance(return_7d, (int, float)):
        price_label = "MOVIMENTO INSUFICIENTE"
    elif return_1d > 0 and return_7d > 0:
        price_label = "ALTA OBSERVADA · 24H E 7D"
    elif return_1d < 0 and return_7d < 0:
        price_label = "BAIXA OBSERVADA · 24H E 7D"
    else:
        price_label = "MOVIMENTO MISTO · 24H VS 7D"

    rr_row = next((row for row in skew_rows if isinstance(row.get("RR 25D p.p."), (int, float))), None)
    rr = float(rr_row["RR 25D p.p."]) if rr_row else None
    if rr is None:
        skew_label = "RR25 indisponível"
    elif rr < 0:
        skew_label = f"PUTS MAIS CARAS · RR25 {rr:+.2f} p.p."
    elif rr > 0:
        skew_label = f"CALLS MAIS CARAS · RR25 {rr:+.2f} p.p."
    else:
        skew_label = "ASAS PRÓXIMAS · RR25 0.00 p.p."

    change = summarize_surface_change(deformation)
    repricing = "Sem comparação entre snapshots"
    if change:
        repricing = f"Δ IV mediana {change['median_pp']:+.2f} p.p.; comparação descritiva em {change['matched_cells']} células comuns."

    return {
        "price_label": price_label,
        "return_24h_pct": float(return_1d) if isinstance(return_1d, (int, float)) else None,
        "return_7d_pct": float(return_7d) if isinstance(return_7d, (int, float)) else None,
        "comparisons": comparisons,
        "volatility_label": vol_context,
        "volatility_detail": vol_detail,
        "skew_label": skew_label,
        "repricing": repricing,
        "data_note": "RV é calculada com retornos horários do índice Deribit em janelas passadas. IV é interpolada somente entre vencimentos observados; o comparativo não é valor justo nem previsão da RV futura.",
    }


def build_surface_thermometer(
    *,
    current_price: float | None,
    current_captured_at: str,
    current_analytics: list[dict],
    prior_snapshot: dict | None,
    deformation: dict | None,
) -> dict[str, Any]:
    if not prior_snapshot:
        return {"status": "WAITING", "label": "AGUARDANDO CAPTURA COMPARÁVEL",
                "message": "Faça uma nova coleta deste ativo nesta sessão para medir a variação de preço e da superfície."}
    old_price = prior_snapshot.get("underlying_price")
    if not isinstance(current_price, (int, float)) or not isinstance(old_price, (int, float)) or old_price <= 0:
        return {"status": "INCOMPLETE", "label": "COMPARAÇÃO INCOMPLETA",
                "message": "A captura anterior não contém um preço válido; atualize a coleta para iniciar uma comparação completa."}
    change = summarize_surface_change(deformation)
    if change is None:
        return {"status": "INCOMPLETE", "label": "SEM DOMÍNIO COMUM",
                "message": "As duas superfícies não têm maturidades e regiões de moneyness suficientes em comum."}

    price_change_pct = float((current_price / old_price - 1) * 100)
    iv_change_pp = float(change["median_pp"])
    if price_change_pct > 0 and iv_change_pp > 0:
        label = "PREÇO SUBIU · IV EXPANDIU"
    elif price_change_pct > 0 and iv_change_pp < 0:
        label = "PREÇO SUBIU · IV COMPRIMIU"
    elif price_change_pct < 0 and iv_change_pp > 0:
        label = "PREÇO CAIU · IV EXPANDIU"
    elif price_change_pct < 0 and iv_change_pp < 0:
        label = "PREÇO CAIU · IV COMPRIMIU"
    elif price_change_pct == 0 and iv_change_pp == 0:
        label = "SEM VARIAÇÃO MEDIANA DETECTADA"
    elif price_change_pct == 0:
        label = "PREÇO ESTÁVEL · IV MUDOU"
    else:
        label = "PREÇO MUDOU · IV MEDIANA ESTÁVEL"

    old_rows = {str(row.get("vencimento")): row for row in prior_snapshot.get("analytics", []) if row.get("vencimento")}
    rr_changes = []
    for row in current_analytics:
        expiry = str(row.get("vencimento"))
        old_row = old_rows.get(expiry)
        current_rr = row.get("RR 25D p.p.")
        old_rr = old_row.get("RR 25D p.p.") if old_row else None
        if isinstance(current_rr, (int, float)) and isinstance(old_rr, (int, float)):
            rr_changes.append(float(current_rr - old_rr))
    captured_at = prior_snapshot.get("captured_at")
    elapsed_seconds = None
    if captured_at:
        from datetime import datetime
        try:
            elapsed_seconds = max(0.0, (datetime.fromisoformat(current_captured_at) - datetime.fromisoformat(captured_at)).total_seconds())
        except (TypeError, ValueError):
            elapsed_seconds = None
    return {
        "status": "READY",
        "label": label,
        "price_change_pct": price_change_pct,
        "iv_change": change,
        "rr25_change_pp": float(np.median(rr_changes)) if rr_changes else None,
        "rr25_matched_expiries": len(rr_changes),
        "elapsed_seconds": elapsed_seconds,
        "message": "Co-movimento observado entre duas capturas; não indica causa nem direção futura.",
    }


def build_volatility_interpretation(
    *,
    asset: str,
    quality: dict,
    surface: dict,
    skew_rows: list[dict],
    selected_model: str,
    model_diagnostics: dict,
    deformation: dict | None = None,
    market_history: dict | None = None,
) -> dict[str, Any]:
    observed_count = int(surface.get("observed_count", 0))
    expiry_count = int(surface.get("expiry_count", 0))
    normalized = max(0, int(quality.get("normalized_quotes", 0)))
    fresh = max(0, int(quality.get("fresh_quotes", 0)))
    fresh_fraction = fresh / normalized if normalized else 0.0
    reasons = []
    if not surface.get("ready"):
        reasons.append(surface.get("reason") or "superfície indisponível")
    if observed_count < 30:
        reasons.append(f"somente {observed_count} pontos utilizáveis (mínimo interno: 30)")
    if expiry_count < 3:
        reasons.append(f"somente {expiry_count} vencimentos com cobertura")
    if fresh_fraction < 0.50:
        reasons.append(f"apenas {fresh_fraction:.0%} dos contratos têm timestamp recente")

    complete = not reasons
    sections: list[dict[str, str]] = []
    atm_rows = [row for row in skew_rows if isinstance(row.get("ATM IV %"), (int, float))]
    if atm_rows:
        short = atm_rows[0]
        long = atm_rows[-1]
        if len(atm_rows) == 1:
            term_text = f"ATM IV observada em {short['DTE']:.1f} DTE: {short['ATM IV %']:.2f}%. Há apenas um vencimento com ATM mensurável; não classifico a inclinação temporal."
        else:
            difference = long["ATM IV %"] - short["ATM IV %"]
            if difference > 0.5:
                shape = "A IV ATM é maior nos vencimentos longos do que no curto, indicando maior volatilidade implícita precificada adiante."
            elif difference < -0.5:
                shape = "A IV ATM é maior no vencimento curto do que nos longos, indicando concentração relativa de volatilidade implícita no horizonte próximo."
            else:
                shape = "A IV ATM entre o vencimento curto e o longo está próxima nesta captura."
            term_text = f"ATM curta {short['ATM IV %']:.2f}% ({short['DTE']:.1f} DTE) e longa {long['ATM IV %']:.2f}% ({long['DTE']:.1f} DTE). {shape}"
            negative_forward = [row for row in atm_rows if "negativa" in str(row.get("Forward variance status", ""))]
            if negative_forward:
                term_text += f" Há {len(negative_forward)} variância(s) forward negativa(s); trato como inconsistência/alerta de ajuste, não como risco negativo."
        sections.append({"title": "Nível e prazo", "text": term_text})
    else:
        sections.append({"title": "Nível e prazo", "text": "Não há ATM IV válida suficiente para interpretar a estrutura temporal."})

    rr_row = next((row for row in skew_rows if row.get("RR 25D p.p.") is not None), None)
    if rr_row:
        rr = float(rr_row["RR 25D p.p."])
        if rr < 0:
            skew_text = f"RR25 {rr:+.2f} p.p.: a IV da asa de puts está acima da asa de calls por {abs(rr):.2f} p.p."
        elif rr > 0:
            skew_text = f"RR25 {rr:+.2f} p.p.: a IV da asa de calls está acima da asa de puts por {rr:.2f} p.p."
        else:
            skew_text = "RR25 próximo de zero: asas de calls e puts estão semelhantes nesta convenção."
        bf = rr_row.get("BF 25D p.p.")
        if isinstance(bf, (int, float)):
            skew_text += f" BF25 {bf:+.2f} p.p. em relação à ATM."
        skew_text += " Isso descreve assimetria de preço de volatilidade, não direção esperada do ativo."
    else:
        skew_text = "RR25/BF25 não calculáveis: a cadeia não oferece pares de deltas que envolvam 25D sem extrapolação."
    sections.append({"title": "Assimetria", "text": skew_text})

    change = summarize_surface_change(deformation)
    if change:
        change_text = (f"Desde a captura anterior comparável, a mediana da superfície mudou {change['median_pp']:+.2f} p.p.; "
                       f"ATM {_fmt_pp(change['atm_pp'])}, asa de puts {_fmt_pp(change['put_wing_pp'])} e asa de calls {_fmt_pp(change['call_wing_pp'])}. "
                       f"Comparação em {change['matched_cells']} células comuns, com maturidades aproximadas até 0,10 DTE.")
    else:
        change_text = "Ainda não há duas capturas desta sessão com domínio e vencimentos comuns suficientes para medir deformação."
    sections.append({"title": "Mudança na sessão", "text": change_text})

    if selected_model == "SSVI" and model_diagnostics.get("valid"):
        model_text = "SSVI passou nas checagens numéricas de butterfly e calendário dentro do domínio comum observado; isso não certifica regiões sem dados."
    elif selected_model == "Raw SVI":
        model_text = f"Raw SVI aprovado em {model_diagnostics.get('valid_slices', 0)} fatias e nos checks de calendário amostrados; não representa validação fora do domínio observado."
    else:
        model_text = "A calibração SVI/SSVI não foi aprovada nesta captura; a leitura usa a malha observada/interpolada e não presume um ajuste paramétrico válido."
    sections.append({"title": "Qualidade do ajuste", "text": model_text})

    if complete:
        headline = f"{asset}: leitura estrutural disponível, baseada em {observed_count} pontos e {expiry_count} vencimentos."
        status = "LEITURA DISPONÍVEL"
    else:
        headline = f"{asset}: leitura parcial; não há base suficiente para uma síntese forte."
        status = "COBERTURA LIMITADA"
    return {
        "asset": asset,
        "status": status,
        "headline": headline,
        "sections": sections,
        "limitations": reasons,
        "decision_context": build_decision_context(
            skew_rows=skew_rows,
            market_history=market_history,
            deformation=deformation,
            coverage_complete=complete,
        ),
        "disclaimer": "IV expressa preço de volatilidade; não é previsão direcional, probabilidade física nem recomendação operacional.",
    }
