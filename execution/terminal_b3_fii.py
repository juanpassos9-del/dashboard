"""IFIX constituent collection and deterministic FII market analytics."""

from __future__ import annotations

import base64
import json
import math
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests

IFIX_TICKER = "IFIX.SA"
IFIX_PORTFOLIO_URL = "https://sistemaswebb3-listados.b3.com.br/indexProxy/indexCall/GetPortfolioDay/{}"
IFIX_HISTORY_URL = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{}"

# Used only when the public B3 portfolio endpoint is unavailable. The live
# portfolio remains the preferred universe and is refreshed with the quote data.
FII_FALLBACK_SYMBOLS = (
    "AFHI11", "ALZR11", "BCFF11", "BCRI11", "BRCO11", "BRCR11", "BTLG11",
    "CPTS11", "DEVA11", "GARE11", "GGRC11", "HCTR11", "HGBS11", "HGCR11",
    "HGRE11", "HGLG11", "HSML11", "IRDM11", "KNSC11", "KNCR11", "KNHY11",
    "KNIP11", "KNRI11", "MALL11", "MXRF11", "PATL11", "PVBI11", "RBRF11",
    "RBRR11", "RECR11", "RZTR11", "SNCI11", "TGAR11", "TRXF11", "VGHF11",
    "VGIR11", "VILG11", "VISC11", "XPLG11", "XPML11",
)


def _weight(value: Any) -> float | None:
    if value is None:
        return None
    try:
        raw = str(value).strip()
        parsed = float(raw.replace(".", "").replace(",", ".") if "," in raw else raw)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _fallback_universe() -> list[dict[str, Any]]:
    return [
        {
            "symbol": symbol,
            "ticker": f"{symbol}.SA",
            "name": symbol,
            "class": "FII",
            "sector": "FII · IFIX (cesta de contingência)",
            "weight_pct": None,
        }
        for symbol in FII_FALLBACK_SYMBOLS
    ]


def fetch_ifix_constituents() -> dict[str, Any]:
    """Read the current theoretical IFIX portfolio from B3, with a bounded fallback."""
    params = {
        "language": "pt-br",
        "pageNumber": 1,
        "pageSize": 200,
        "index": "IFIX",
        "segment": "1",
    }
    token = base64.b64encode(json.dumps(params, separators=(",", ":")).encode("utf-8")).decode("ascii")
    try:
        response = requests.get(
            IFIX_PORTFOLIO_URL.format(token),
            headers={"User-Agent": "TerminalTTS/1.0 (market-data research)"},
            timeout=12,
        )
        response.raise_for_status()
        payload = response.json()
        raw_rows = payload.get("results") if isinstance(payload, dict) else None
        rows = []
        for item in raw_rows or []:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("cod") or "").strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{4,8}", symbol):
                continue
            rows.append({
                "symbol": symbol,
                "ticker": f"{symbol}.SA",
                "name": str(item.get("asset") or symbol).strip(),
                "class": "FII",
                "sector": "FII · IFIX",
                "weight_pct": _weight(item.get("part")),
            })
        if not rows:
            raise ValueError("A carteira retornou sem componentes válidos.")
        header = payload.get("header") or {}
        return {
            "rows": rows,
            "source": "B3 · carteira teórica IFIX",
            "date": header.get("date"),
            "note": None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {
            "rows": _fallback_universe(),
            "source": "Cesta de contingência · composição B3 indisponível",
            "date": None,
            "note": f"A carteira atual do IFIX não foi recebida ({type(exc).__name__}); foi usada uma cesta local de FIIs para manter a análise disponível.",
        }


def _brazilian_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        raw = str(value).strip()
        parsed = float(raw.replace(".", "").replace(",", ".") if "," in raw else raw)
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    except (TypeError, ValueError):
        return None


def fetch_ifix_history(years: list[int] | None = None) -> pd.DataFrame:
    """Fetch official daily IFIX levels from B3's public year-by-month matrix."""
    current_year = datetime.now(ZoneInfo("America/Sao_Paulo")).year
    requested_years = sorted(set(years or [current_year - 1, current_year]))
    observations: dict[pd.Timestamp, float] = {}
    for year in requested_years:
        params = {"language": "pt-br", "index": "IFIX", "year": str(year)}
        token = base64.b64encode(json.dumps(params, separators=(",", ":")).encode("utf-8")).decode("ascii")
        try:
            response = requests.get(
                IFIX_HISTORY_URL.format(token),
                headers={"User-Agent": "TerminalTTS/1.0 (market-data research)"},
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
            results = payload.get("results") if isinstance(payload, dict) else None
            for item in results or []:
                if not isinstance(item, dict):
                    continue
                day = int(item.get("day"))
                for month in range(1, 13):
                    value = _brazilian_number(item.get(f"rateValue{month}"))
                    if value is None:
                        continue
                    try:
                        observations[pd.Timestamp(year=year, month=month, day=day)] = value
                    except ValueError:
                        continue
        except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError):
            continue
    if not observations:
        return pd.DataFrame(columns=["Close"])
    return pd.DataFrame({"Close": pd.Series(observations).sort_index()})


def _close(frame: pd.DataFrame | None) -> pd.Series:
    if frame is None or frame.empty or "Close" not in frame:
        return pd.Series(dtype=float)
    values = pd.to_numeric(frame["Close"], errors="coerce")
    return values[values > 0].dropna()


def _return(close: pd.Series, sessions: int) -> float | None:
    if len(close) <= sessions:
        return None
    base, latest = float(close.iloc[-sessions - 1]), float(close.iloc[-1])
    return (latest / base - 1) * 100 if base > 0 else None


def _breadth(values: list[float]) -> float | None:
    return sum(value > 0 for value in values) / len(values) * 100 if values else None


def _median(values: list[float]) -> float | None:
    return float(pd.Series(values, dtype=float).median()) if values else None


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def build_fii_intelligence(data: dict[str, Any] | None) -> dict[str, Any]:
    """Describe breadth and relative strength in the covered IFIX constituents."""
    data = data or {}
    rows = [row for row in (data.get("rows") or []) if isinstance(row, dict)]
    weekly = [row for row in rows if _number(row.get("return_5d")) is not None]
    relative = [row for row in rows if _number(row.get("relative_5d")) is not None]
    breadth = _number((data.get("breadth") or {}).get("5d"))
    median_weekly = _number((data.get("median_return") or {}).get("5d"))
    ifix_weekly = _number((data.get("benchmark") or {}).get("return_5d"))
    median_relative = _number((data.get("weekly_relative") or {}).get("median_pp"))

    if len(weekly) < 3:
        headline = "Cobertura insuficiente para uma leitura ampla dos FIIs"
        detail = f"Há {len(weekly)} fundos com retorno semanal calculável; a amostra não sustenta uma classificação de amplitude."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly > 0:
        headline = "Avanço semanal disseminado, com IFIX positivo"
        detail = f"{breadth:.0f}% dos FIIs cobertos subiram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly < 0:
        headline = "Pressão semanal disseminada, com IFIX negativo"
        detail = f"{100 - breadth:.0f}% dos FIIs cobertos caíram em cinco pregões; retorno mediano de {median_weekly:+.2f}% e IFIX em {ifix_weekly:+.2f}%."
    elif breadth is not None and breadth >= 60 and ifix_weekly is not None and ifix_weekly <= 0:
        headline = "Amplitude positiva sem confirmação do IFIX"
        detail = f"A maioria dos fundos cobertos avançou ({breadth:.0f}%), mas o IFIX não acompanhou ({ifix_weekly:+.2f}%), sugerindo desempenho desigual entre componentes."
    elif breadth is not None and breadth <= 40 and ifix_weekly is not None and ifix_weekly >= 0:
        headline = "IFIX resiliente apesar da maioria em queda"
        detail = f"Só {breadth:.0f}% dos fundos cobertos subiram, enquanto o IFIX marcou {ifix_weekly:+.2f}%; o índice e a amplitude estão divergentes."
    else:
        breadth_text = f"{breadth:.0f}%" if breadth is not None else "indisponível"
        median_text = f"{median_weekly:+.2f}%" if median_weekly is not None else "indisponível"
        headline = "Rotação e dispersão entre os FIIs"
        detail = f"A amplitude semanal foi de {breadth_text} e o retorno mediano de {median_text}; a direção não foi uniforme na cesta coberta."

    best_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0, reverse=True)[:3]
    weakest_relative = sorted(relative, key=lambda row: _number(row.get("relative_5d")) or 0)[:3]
    return {
        "headline": headline,
        "detail": detail,
        "coverage": len(rows),
        "weekly_coverage": len(weekly),
        "median_relative_pp": median_relative,
        "relative_leaders": best_relative,
        "relative_laggards": weakest_relative,
        "basis": "Retornos de fechamento ajustado e comparação com IFIX; descrição estatística da amostra, não recomendação.",
    }


def build_fii_report(
    frames: dict[str, pd.DataFrame],
    constituents: list[dict[str, Any]] | None,
    *,
    ifix_ticker: str = IFIX_TICKER,
    constituent_source: str | None = None,
    constituent_date: str | None = None,
    constituent_note: str | None = None,
    benchmark_source: str | None = None,
) -> dict[str, Any]:
    """Build daily, weekly, monthly, quarterly and risk metrics for IFIX FIIs."""
    index_close = _close(frames.get(ifix_ticker))
    index_returns = {
        "1d": _return(index_close, 1),
        "5d": _return(index_close, 5),
        "21d": _return(index_close, 21),
        "63d": _return(index_close, 63),
    }
    benchmark_date = pd.Timestamp(index_close.index[-1]).normalize() if not index_close.empty else None
    rows: list[dict[str, Any]] = []
    for asset in constituents or []:
        ticker = str(asset.get("ticker") or "").strip()
        if not ticker:
            continue
        frame = frames.get(ticker)
        close = _close(frame)
        if close.empty:
            continue
        if benchmark_date is not None:
            close = close[pd.DatetimeIndex(pd.to_datetime(close.index)).normalize() <= benchmark_date]
        if close.empty:
            continue
        last_date = pd.Timestamp(close.index[-1]).normalize()
        benchmark_aligned = benchmark_date is not None and last_date == benchmark_date
        returns = close.pct_change().dropna()
        daily_returns = {
            "return_1d": _return(close, 1),
            "return_5d": _return(close, 5),
            "return_21d": _return(close, 21),
            "return_63d": _return(close, 63),
        }
        if benchmark_date is not None and not benchmark_aligned:
            daily_returns = {key: None for key in daily_returns}
        volume = pd.to_numeric(frame.get("Volume", pd.Series(dtype=float)), errors="coerce")
        volume = volume.reindex(close.index).dropna()
        turnover = (close.reindex(volume.index) * volume).dropna()
        ma20 = float(close.tail(20).mean()) if len(close) >= 20 else None
        ma50 = float(close.tail(50).mean()) if len(close) >= 50 else None
        price = float(close.iloc[-1])
        if ma20 is not None and ma50 is not None and price > ma20 > ma50:
            trend = "Alta alinhada"
        elif ma20 is not None and ma50 is not None and price < ma20 < ma50:
            trend = "Baixa alinhada"
        elif ma20 is None or ma50 is None:
            trend = "Histórico insuficiente"
        else:
            trend = "Misto"
        drawdown = close.tail(64) / close.tail(64).cummax() - 1
        volatility = float(returns.tail(21).std(ddof=1) * math.sqrt(252) * 100) if len(returns) >= 10 else None
        rows.append({
            **asset,
            "price": price,
            "date": last_date.date().isoformat(),
            "benchmark_aligned": benchmark_aligned,
            **daily_returns,
            "relative_1d": daily_returns["return_1d"] - index_returns["1d"] if daily_returns["return_1d"] is not None and index_returns["1d"] is not None else None,
            "relative_5d": daily_returns["return_5d"] - index_returns["5d"] if daily_returns["return_5d"] is not None and index_returns["5d"] is not None else None,
            "relative_21d": daily_returns["return_21d"] - index_returns["21d"] if daily_returns["return_21d"] is not None and index_returns["21d"] is not None else None,
            "relative_63d": daily_returns["return_63d"] - index_returns["63d"] if daily_returns["return_63d"] is not None and index_returns["63d"] is not None else None,
            "volatility_21d_annualized": volatility,
            "max_drawdown_63d": float(drawdown.min() * 100) if not drawdown.empty else None,
            "turnover_proxy_20d_brl": float(turnover.tail(20).median()) if len(turnover) >= 5 else None,
            "trend": trend,
        })

    available = {
        period: [row[key] for row in rows if row.get(key) is not None]
        for period, key in (("1d", "return_1d"), ("5d", "return_5d"), ("21d", "return_21d"), ("63d", "return_63d"))
    }
    weekly_relative = [row["relative_5d"] for row in rows if row.get("relative_5d") is not None]
    outperforming = sum(value > 0 for value in weekly_relative)
    return {
        "rows": rows,
        "benchmark": {
            "symbol": "IFIX",
            "ticker": ifix_ticker,
            "price": float(index_close.iloc[-1]) if not index_close.empty else None,
            "date": benchmark_date.date().isoformat() if benchmark_date is not None else None,
            **{f"return_{period}": value for period, value in index_returns.items()},
        },
        "coverage": {
            "available": len(rows),
            "aligned": sum(bool(row.get("benchmark_aligned")) for row in rows),
            "universe": len(constituents or []),
        },
        "breadth": {period: _breadth(values) for period, values in available.items()},
        "median_return": {period: _median(values) for period, values in available.items()},
        "weekly_relative": {
            "outperforming": outperforming,
            "valid": len(weekly_relative),
            "share_pct": outperforming / len(weekly_relative) * 100 if weekly_relative else None,
            "median_pp": _median(weekly_relative),
        },
        "constituent_source": constituent_source or "Fonte não identificada",
        "constituent_date": constituent_date,
        "constituent_note": constituent_note,
        "quote_source": "Yahoo Finance · FIIs em histórico diário ajustado; atraso possível",
        "benchmark_source": benchmark_source or "Yahoo Finance · histórico diário; atraso possível",
    }
