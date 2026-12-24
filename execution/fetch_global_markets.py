import yfinance as yf
import pandas as pd
import json
import os
import time
import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from execution.market_data_engine import FRESHNESS_LIMITS_SECONDS, quote_age_seconds
from execution.di_curve import extract_di_contracts

try:
    from execution.lse_client import fetch_lse_quote
except Exception:
    try:
        from lse_client import fetch_lse_quote
    except Exception:
        fetch_lse_quote = None

try:
    from execution.fetch_di_futuro import build_di_futuro_payload
except Exception:
    try:
        from fetch_di_futuro import build_di_futuro_payload
    except Exception:
        build_di_futuro_payload = None

try:
    from execution.fetch_treasury_yields import TREASURY_SYMBOLS, fetch_tradingview_treasury_candidate
except Exception:
    try:
        from fetch_treasury_yields import TREASURY_SYMBOLS, fetch_tradingview_treasury_candidate
    except Exception:
        TREASURY_SYMBOLS = {}
        fetch_tradingview_treasury_candidate = None

try:
    from execution.fetch_commodity_futures import COMMODITY_FUTURES, fetch_tradingview_commodity_candidate
except Exception:
    try:
        from fetch_commodity_futures import COMMODITY_FUTURES, fetch_tradingview_commodity_candidate
    except Exception:
        COMMODITY_FUTURES = {}
        fetch_tradingview_commodity_candidate = None

try:
    import tomllib
except Exception:
    tomllib = None


BR_TZ = ZoneInfo("America/Sao_Paulo")
NY_TZ = ZoneInfo("America/New_York")

EXTENDED_HOURS_TICKERS = {
    "EEM", "EMB", "EWZ", "EWZS", "ILF", "PBR", "VALE", "ITUB", "BBD", "BDORY",
    "SPY", "XOP", "XLE", "XLK", "XLP", "XLB", "XLI", "XLV", "XLRE", "XBI", "XLY", "XLC",
}
PREMARKET_CHANGE_TICKERS = {"BBD", "BDORY", "ITUB", "VALE", "PBR", "EWZ", "EWZS", "EEM"}
PREMARKET_CHANGE_CUTOFF = (10, 30)


TWELVE_SYMBOL_MAP = {
    "^GSPC": "SPY",
    "^IXIC": "QQQ",
    "^DJI": "DIA",
    "^RUT": "IWM",
    "^VIX": "VIX",
    "DX-Y.NYB": "UUP",
    "BRL=X": "USD/BRL",
    "EURUSD=X": "EUR/USD",
    "GBPUSD=X": "GBP/USD",
    "JPY=X": "USD/JPY",
    "AUDUSD=X": "AUD/USD",
    "CAD=X": "USD/CAD",
    "CHF=X": "USD/CHF",
    "BZ=F": "BNO",
    "CL=F": "USO",
    "NG=F": "UNG",
    "GC=F": "GLD",
    "SI=F": "SLV",
    "HG=F": "CPER",
    "EEM": "EEM",
    "EMB": "EMB",
    "EWZ": "EWZ",
    "ILF": "ILF",
    "SPY": "SPY",
    "XOP": "XOP",
    "XLE": "XLE",
    "XLK": "XLK",
    "XLP": "XLP",
    "XLB": "XLB",
    "XLI": "XLI",
    "XLV": "XLV",
    "XLRE": "XLRE",
    "XBI": "XBI",
    "XLY": "XLY",
    "XLC": "XLC",
    "PBR": "PBR",
    "VALE": "VALE",
    "ITUB": "ITUB",
    "BBD": "BBD",
    "BTC-USD": "BTC/USD",
    "ETH-USD": "ETH/USD",
    "SOL-USD": "SOL/USD",
}


ALPHA_SYMBOL_MAP = {
    "^GSPC": "SPY",
    "^IXIC": "QQQ",
    "^DJI": "DIA",
    "^RUT": "IWM",
    "DX-Y.NYB": "UUP",
    "BZ=F": "BNO",
    "CL=F": "USO",
    "NG=F": "UNG",
    "GC=F": "GLD",
    "SI=F": "SLV",
    "HG=F": "CPER",
    "EEM": "EEM",
    "EMB": "EMB",
    "EWZ": "EWZ",
    "ILF": "ILF",
    "SPY": "SPY",
    "XOP": "XOP",
    "XLE": "XLE",
    "XLK": "XLK",
    "XLP": "XLP",
    "XLB": "XLB",
    "XLI": "XLI",
    "XLV": "XLV",
    "XLRE": "XLRE",
    "XBI": "XBI",
    "XLY": "XLY",
    "XLC": "XLC",
    "PBR": "PBR",
    "VALE": "VALE",
    "ITUB": "ITUB",
    "BBD": "BBD",
}


BRAPI_SYMBOL_MAP = {
    "^BVSP": "IBOV",
}


def _get_config_value(*names):
    for name in names:
        value = os.getenv(name)
        if value:
            return str(value)

    try:
        import streamlit as st

        for name in names:
            value = st.secrets.get(name, "")
            if value:
                return str(value)
    except Exception:
        pass

    secrets_path = Path(".streamlit") / "secrets.toml"
    if not secrets_path.exists():
        return ""

    try:
        if tomllib is not None:
            with secrets_path.open("rb") as fp:
                secrets = tomllib.load(fp)
        else:
            secrets = {}
            for raw_line in secrets_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                secrets[key.strip()] = value.strip().strip('"').strip("'")
    except Exception:
        return ""

    for name in names:
        value = secrets.get(name)
        if value:
            return str(value)
    return ""


def _to_utc_timestamp(value, assume_tz=timezone.utc):
    if value is None or value == "":
        return None
    try:
        ts = pd.Timestamp(value)
        if pd.isna(ts):
            return None
        if ts.tzinfo is None:
            ts = ts.tz_localize(assume_tz)
        else:
            ts = ts.tz_convert(timezone.utc)
        return ts.to_pydatetime().astimezone(timezone.utc)
    except Exception:
        return None


def _age_seconds(source_time):
    if not source_time:
        return None
    try:
        return max(0.0, (datetime.now(timezone.utc) - source_time.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return None


def _finite_float(value):
    try:
        num = float(value)
        if math.isfinite(num):
            return num
    except Exception:
        pass
    return None


def _round_price(value):
    value = float(value)
    return float(round(value, 2) if abs(value) > 10 else round(value, 4))


def _uses_premarket_change(ticker_symbol, now_br=None):
    if ticker_symbol not in PREMARKET_CHANGE_TICKERS:
        return False
    now_br = now_br or datetime.now(timezone.utc).astimezone(BR_TZ)
    cutoff_hour, cutoff_minute = PREMARKET_CHANGE_CUTOFF
    return (now_br.hour, now_br.minute) < (cutoff_hour, cutoff_minute)


def _extended_hours_snapshot(ticker_symbol, ticker_df, now_br=None):
    """Separa sessao regular de pre/pos-market para ativos listados nos EUA."""
    if ticker_symbol not in EXTENDED_HOURS_TICKERS or ticker_df is None or ticker_df.empty:
        return {}
    try:
        clean = ticker_df.dropna(subset=["Close"]).copy()
        if clean.empty:
            return {}
        index = pd.DatetimeIndex(clean.index)
        if index.tz is None:
            index = index.tz_localize(timezone.utc)
        index = index.tz_convert(NY_TZ)
        clean.index = index
        clean = clean.sort_index()

        minutes = clean.index.hour * 60 + clean.index.minute
        regular = clean[(minutes >= 570) & (minutes < 960)]
        if regular.empty:
            return {}

        regular_dates = list(dict.fromkeys(regular.index.date))
        closes = []
        for session_date in regular_dates:
            session = regular[regular.index.date == session_date]
            if not session.empty:
                closes.append((session_date, float(session["Close"].iloc[-1]), session))
        if not closes:
            return {}

        now_utc = datetime.now(timezone.utc)
        now_br = now_br or now_utc.astimezone(BR_TZ)
        now_br = now_br.astimezone(BR_TZ)
        now_ny = now_br.astimezone(NY_TZ)
        session_date = now_ny.date()
        session_minutes = now_ny.hour * 60 + now_ny.minute
        is_weekday = now_ny.weekday() < 5
        if is_weekday and 240 <= session_minutes < 570:
            market_state = "PRE"
            extended = clean[(clean.index.date == session_date) & (minutes >= 240) & (minutes < 570)]
            available_regular = [row for row in closes if row[0] < session_date]
        elif is_weekday and 570 <= session_minutes < 960:
            market_state = "REGULAR"
            extended = pd.DataFrame()
            available_regular = [row for row in closes if row[0] <= session_date]
        elif is_weekday and 960 <= session_minutes < 1200:
            market_state = "POST"
            extended = clean[(clean.index.date == session_date) & (minutes >= 960) & (minutes < 1200)]
            available_regular = [row for row in closes if row[0] <= session_date]
        else:
            market_state = "CLOSED"
            extended = pd.DataFrame()
            available_regular = [row for row in closes if row[0] <= session_date]

        if not available_regular:
            return {}
        regular_date, regular_price, regular_session = available_regular[-1]
        prior_regular = [row for row in closes if row[0] < regular_date]
        previous_regular_close = prior_regular[-1][1] if prior_regular else regular_price
        regular_change = (
            ((regular_price - previous_regular_close) / previous_regular_close) * 100
            if previous_regular_close > 0 else 0.0
        )

        result = {
            "regular_price": _round_price(regular_price),
            "regular_change": float(round(regular_change, 2)),
            "regular_prev_close": _round_price(previous_regular_close),
            "regular_high": _round_price(float(regular_session["High"].max())),
            "regular_low": _round_price(float(regular_session["Low"].min())),
            "regular_session_date": str(regular_date),
            "market_state": market_state,
        }
        if market_state in {"PRE", "POST"} and not extended.empty:
            extended_price = float(extended["Close"].iloc[-1])
            extended_timestamp = extended.index[-1].isoformat()
            extended_change = (
                ((extended_price - previous_regular_close) / previous_regular_close) * 100
                if previous_regular_close > 0 else 0.0
            )
            result.update({
                "extended_price": _round_price(extended_price),
                "extended_change": float(round(extended_change, 2)),
                "extended_session": market_state,
                "extended_timestamp": extended_timestamp,
            })
            if _uses_premarket_change(ticker_symbol, now_br):
                result.update({
                    "price": _round_price(extended_price),
                    "change": float(round(extended_change, 2)),
                    "high": _round_price(max(float(regular_session["High"].max()), float(extended["High"].max()))),
                    "low": _round_price(min(float(regular_session["Low"].min()), float(extended["Low"].min()))),
                    "source_timestamp": extended_timestamp,
                    "age_seconds": float(round(_age_seconds(_to_utc_timestamp(extended.index[-1])) or 0, 1)),
                    "change_basis": "previous_close_including_premarket",
                    "change_window": "before_10_30_sao_paulo",
                })
        if _uses_premarket_change(ticker_symbol, now_br) and market_state == "PRE" and extended.empty:
            result["change_basis"] = "previous_close_waiting_for_premarket_quote"
            result["change_window"] = "before_10_30_sao_paulo"
        return result
    except Exception as exc:
        print(f"[!] Erro ao separar pre/pos-market de {ticker_symbol}: {exc}")
        return {}


def _derive_brlusd_candidate(us_dbrl_item):
    if not isinstance(us_dbrl_item, dict):
        return None
    price = _finite_float(us_dbrl_item.get("price"))
    if price is None or price <= 0:
        return None

    high = _finite_float(us_dbrl_item.get("high"))
    low = _finite_float(us_dbrl_item.get("low"))
    prev_close = _finite_float(us_dbrl_item.get("prev_close"))
    change = _finite_float(us_dbrl_item.get("change"))
    change_5m = _finite_float(us_dbrl_item.get("change_5m"))

    derived = {
        "name": "BRLUSD",
        "symbol": "BRLUSD",
        "source_symbol": "1/BRL=X",
        "source": "Derived from USDBRL",
        "source_timestamp": us_dbrl_item.get("source_timestamp"),
        "age_seconds": us_dbrl_item.get("age_seconds"),
        "price": _round_price(1.0 / price),
        "change": float(round(-change, 2)) if change is not None else None,
        "change_5m": float(round(-change_5m, 2)) if change_5m is not None else None,
        "derived_from": us_dbrl_item.get("name") or us_dbrl_item.get("symbol") or "USDBRL",
    }
    if low and low > 0:
        derived["high"] = _round_price(1.0 / low)
    else:
        derived["high"] = derived["price"]
    if high and high > 0:
        derived["low"] = _round_price(1.0 / high)
    else:
        derived["low"] = derived["price"]
    if prev_close and prev_close > 0:
        derived["prev_close"] = _round_price(1.0 / prev_close)
    return derived


def _candidate_from_frame(name, ticker_symbol, ticker_df, source="Yahoo Finance", source_symbol=None):
    try:
        clean_df = ticker_df.dropna(subset=["Close"]).copy()
        if clean_df.empty:
            return None

        session_df = _latest_session_frame(ticker_df)
        last_price = float(clean_df["Close"].iloc[-1])
        high_price = float(session_df["High"].max()) if "High" in session_df.columns and not session_df.empty else last_price
        low_price = float(session_df["Low"].min()) if "Low" in session_df.columns and not session_df.empty else last_price

        latest_session_date = clean_df.index[-1].date()
        prev_close = _previous_session_close(ticker_df, latest_session_date)
        if not prev_close or prev_close <= 0:
            prev_close = last_price

        change = ((last_price - prev_close) / prev_close) * 100 if prev_close else 0.0
        change_5m = _change_5m(ticker_df, last_price)
        source_time = _to_utc_timestamp(clean_df.index[-1], assume_tz=timezone.utc)
        age = _age_seconds(source_time)

        candidate = {
            "name": name,
            "symbol": ticker_symbol,
            "source_symbol": source_symbol or ticker_symbol,
            "source": source,
            "source_timestamp": source_time.isoformat() if source_time else None,
            "age_seconds": float(round(age, 1)) if age is not None else None,
            "price": _round_price(last_price),
            "high": _round_price(high_price),
            "low": _round_price(low_price),
            "change": float(round(change, 2)),
            "change_5m": float(round(change_5m, 2)) if change_5m is not None else None,
            "prev_close": _round_price(prev_close),
        }
        extended_snapshot = _extended_hours_snapshot(ticker_symbol, ticker_df)
        if extended_snapshot:
            candidate.update(extended_snapshot)
            premarket_change_active = bool(extended_snapshot.get("change_basis", "").startswith("previous_close"))
            if not premarket_change_active:
                candidate["price"] = extended_snapshot["regular_price"]
                candidate["change"] = extended_snapshot["regular_change"]
            candidate["prev_close"] = extended_snapshot["regular_prev_close"]
            if not premarket_change_active:
                candidate["high"] = extended_snapshot["regular_high"]
                candidate["low"] = extended_snapshot["regular_low"]
        return candidate
    except Exception as e:
        print(f"[!] Erro ao montar candidato {name} ({ticker_symbol}) via {source}: {e}")
        return None


def _parse_intraday_values(values, assume_tz=NY_TZ):
    rows = []
    if not isinstance(values, list):
        return pd.DataFrame()
    for row in values:
        try:
            ts = pd.Timestamp(row.get("datetime"))
            if ts.tzinfo is None:
                ts = ts.tz_localize(assume_tz)
            rows.append({
                "time": ts,
                "Open": float(row["open"]),
                "High": float(row["high"]),
                "Low": float(row["low"]),
                "Close": float(row["close"]),
                "Volume": float(row.get("volume", 0) or 0),
            })
        except Exception:
            continue
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).set_index("time").sort_index()


def _fetch_twelve_candidate(name, ticker_symbol):
    api_key = _get_config_value("TWELVE_DATA_API_KEY")
    mapped_symbol = TWELVE_SYMBOL_MAP.get(ticker_symbol)
    if not api_key or not mapped_symbol:
        return None

    params = {
        "symbol": mapped_symbol,
        "interval": "1min",
        "outputsize": 390,
        "apikey": api_key,
        "timezone": "America/New_York",
    }
    try:
        response = requests.get("https://api.twelvedata.com/time_series", params=params, timeout=6)
        payload = response.json()
        if payload.get("status") == "error":
            return None
        df = _parse_intraday_values(payload.get("values"), assume_tz=NY_TZ)
        if df.empty:
            return None
        return _candidate_from_frame(name, ticker_symbol, df, source="Twelve Data", source_symbol=mapped_symbol)
    except Exception as e:
        print(f"[!] Twelve Data falhou para {ticker_symbol}: {e}")
        return None


def _fetch_alpha_candidate(name, ticker_symbol):
    api_key = _get_config_value("ALPHA_VANTAGE_API_KEY")
    mapped_symbol = ALPHA_SYMBOL_MAP.get(ticker_symbol)
    if not api_key or not mapped_symbol:
        return None

    params = {
        "function": "TIME_SERIES_INTRADAY",
        "symbol": mapped_symbol,
        "interval": "1min",
        "outputsize": "compact",
        "apikey": api_key,
    }
    try:
        response = requests.get("https://www.alphavantage.co/query", params=params, timeout=6)
        payload = response.json()
        series = payload.get("Time Series (1min)")
        if not isinstance(series, dict):
            return None
        values = []
        for raw_ts, row in series.items():
            values.append({
                "datetime": raw_ts,
                "open": row.get("1. open"),
                "high": row.get("2. high"),
                "low": row.get("3. low"),
                "close": row.get("4. close"),
                "volume": row.get("5. volume"),
            })
        df = _parse_intraday_values(values, assume_tz=NY_TZ)
        if df.empty:
            return None
        return _candidate_from_frame(name, ticker_symbol, df, source="Alpha Vantage", source_symbol=mapped_symbol)
    except Exception as e:
        print(f"[!] Alpha Vantage falhou para {ticker_symbol}: {e}")
        return None


def _fetch_brapi_candidate(name, ticker_symbol):
    token = _get_config_value("BRAPI_TOKEN", "BRAPI_API_KEY")
    mapped_symbol = BRAPI_SYMBOL_MAP.get(ticker_symbol)
    if not mapped_symbol:
        return None
    params = {"range": "1d", "interval": "1m", "fundamental": "false", "modules": ""}
    if token:
        params["token"] = token
    try:
        response = requests.get(f"https://brapi.dev/api/quote/{mapped_symbol}", params=params, timeout=5)
        payload = response.json()
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            return None
        quote = results[0]
        price = _finite_float(quote.get("regularMarketPrice"))
        prev_close = _finite_float(quote.get("regularMarketPreviousClose"))
        change = _finite_float(quote.get("regularMarketChangePercent"))
        timestamp = quote.get("regularMarketTime")
        source_time = datetime.fromtimestamp(float(timestamp), timezone.utc) if timestamp else None
        if price is None:
            return None
        if prev_close is None or prev_close <= 0:
            prev_close = price
        if change is None:
            change = ((price - prev_close) / prev_close) * 100 if prev_close else 0.0
        age = _age_seconds(source_time)
        return {
            "name": name,
            "symbol": ticker_symbol,
            "source_symbol": mapped_symbol,
            "source": "Brapi",
            "source_timestamp": source_time.isoformat() if source_time else None,
            "age_seconds": float(round(age, 1)) if age is not None else None,
            "price": _round_price(price),
            "high": _round_price(_finite_float(quote.get("regularMarketDayHigh")) or price),
            "low": _round_price(_finite_float(quote.get("regularMarketDayLow")) or price),
            "change": float(round(change, 2)),
            "change_5m": None,
            "prev_close": _round_price(prev_close),
        }
    except Exception as e:
        print(f"[!] Brapi falhou para {ticker_symbol}: {e}")
        return None


def _fetch_lse_candidate(name, ticker_symbol):
    if fetch_lse_quote is None:
        return None
    try:
        payload = fetch_lse_quote(ticker_symbol)
        if not payload or payload.get("df") is None or payload["df"].empty:
            return None
        return _candidate_from_frame(
            name,
            ticker_symbol,
            payload["df"],
            source="London Strategic Edge",
            source_symbol=payload.get("source_symbol") or ticker_symbol,
        )
    except Exception as e:
        print(f"[!] London Strategic Edge falhou para {ticker_symbol}: {e}")
        return None


def _fetch_fred_yield_candidate(name, ticker_symbol):
    if not str(ticker_symbol).startswith("FRED:"):
        return None
    api_key = _get_config_value("FRED_API_KEY", "FRED_KEY")
    if not api_key:
        return _fetch_us02y_yahoo_candidate(name, ticker_symbol)
    series_id = str(ticker_symbol).split(":", 1)[1]
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 10,
    }
    try:
        response = requests.get("https://api.stlouisfed.org/fred/series/observations", params=params, timeout=6)
        response.raise_for_status()
        observations = response.json().get("observations", [])
        values = []
        for obs in observations:
            value = _finite_float(obs.get("value"))
            if value is not None:
                values.append({"date": obs.get("date"), "value": value})
        if len(values) < 2:
            return None
        latest, previous = values[0], values[1]
        price = float(latest["value"])
        prev = float(previous["value"])
        change_pct = ((price - prev) / prev) * 100 if prev else 0.0
        change_bps = (price - prev) * 100.0
        source_time = _to_utc_timestamp(latest.get("date"), assume_tz=timezone.utc)
        age = _age_seconds(source_time)
        return {
            "name": name,
            "symbol": ticker_symbol,
            "source_symbol": series_id,
            "source": "FRED",
            "source_timestamp": source_time.isoformat() if source_time else None,
            "age_seconds": float(round(age, 1)) if age is not None else None,
            "price": _round_price(price),
            "high": _round_price(max(price, prev)),
            "low": _round_price(min(price, prev)),
            "change": float(round(change_pct, 2)),
            "change_bps": float(round(change_bps, 2)),
            "change_5m": None,
            "prev_close": _round_price(prev),
        }
    except Exception as e:
        print(f"[!] FRED falhou para {series_id}: {e}")
        return _fetch_us02y_yahoo_candidate(name, ticker_symbol)


def _fetch_us02y_yahoo_candidate(name, ticker_symbol):
    if ticker_symbol != "FRED:DGS2":
        return None
    try:
        data = yf.download(
            "2YY=F",
            period="10d",
            interval="1d",
            progress=False,
            auto_adjust=False,
            threads=False,
            timeout=8,
        )
        if data is None or data.empty:
            return None
        if isinstance(data.columns, pd.MultiIndex):
            if "2YY=F" in set(data.columns.get_level_values(0)):
                data = data["2YY=F"]
            elif "2YY=F" in set(data.columns.get_level_values(1)):
                data = data.xs("2YY=F", axis=1, level=1)
        candidate = _candidate_from_frame(name, ticker_symbol, data, source="Yahoo Finance", source_symbol="2YY=F")
        if not candidate:
            return None
        try:
            price = _finite_float(candidate.get("price"))
            prev = _finite_float(candidate.get("prev_close"))
            if price is not None and prev is not None:
                candidate["change_bps"] = float(round((price - prev) * 100.0, 2))
        except Exception:
            pass
        candidate["change_5m"] = None
        return candidate
    except Exception as e:
        print(f"[!] Yahoo fallback US02Y falhou: {e}")
        return None


def _fetch_deribit_dvol_candidate(name, ticker_symbol):
    if ticker_symbol != "DERIBIT:BTC-DVOL":
        return None
    try:
        end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        start_ms = end_ms - 24 * 60 * 60 * 1000
        response = requests.get(
            "https://www.deribit.com/api/v2/public/get_volatility_index_data",
            params={
                "currency": "BTC",
                "start_timestamp": start_ms,
                "end_timestamp": end_ms,
                "resolution": "60",
            },
            timeout=8,
        )
        response.raise_for_status()
        candles = (response.json().get("result") or {}).get("data") or []
        valid = []
        for candle in candles:
            if not isinstance(candle, list) or len(candle) < 5:
                continue
            timestamp, open_price, high, low, close = candle[:5]
            values = [_finite_float(value) for value in (timestamp, open_price, high, low, close)]
            if all(value is not None for value in values) and values[4] > 0:
                valid.append(values)
        if not valid:
            return None

        timestamp, open_price, high, low, close = valid[-1]
        previous_close = valid[0][1] if len(valid) > 1 else open_price
        change = ((close - previous_close) / previous_close) * 100 if previous_close else 0.0
        source_time = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc)
        return {
            "name": name,
            "symbol": ticker_symbol,
            "source_symbol": "BTC DVOL",
            "source": "Deribit API",
            "source_timestamp": source_time.isoformat(),
            "age_seconds": float(round(_age_seconds(source_time), 1)),
            "price": _round_price(close),
            "high": _round_price(max(candle[2] for candle in valid)),
            "low": _round_price(min(candle[3] for candle in valid)),
            "change": float(round(change, 2)),
            "change_5m": None,
            "prev_close": _round_price(previous_close),
            "mapping_note": "Índice de volatilidade implícita de 30 dias do Bitcoin; fonte pública Deribit.",
        }
    except Exception as e:
        print(f"[!] Deribit DVOL falhou: {e}")
        return None


def _quote_candidates(name, ticker_symbol, yfinance_df=None):
    candidates = []
    quote_class = None
    if ticker_symbol in TREASURY_SYMBOLS:
        quote_class = "treasury"
    elif ticker_symbol in COMMODITY_FUTURES:
        quote_class = "commodity"
    max_age = FRESHNESS_LIMITS_SECONDS.get(quote_class or "other", FRESHNESS_LIMITS_SECONDS["other"])

    if yfinance_df is not None and not yfinance_df.empty:
        candidate = _candidate_from_frame(name, ticker_symbol, yfinance_df, source="Yahoo Finance")
        if candidate:
            candidates.append(candidate)

    deribit_candidate = _fetch_deribit_dvol_candidate(name, ticker_symbol)
    if deribit_candidate:
        candidates.append(deribit_candidate)

    fred_candidate = _fetch_fred_yield_candidate(name, ticker_symbol)
    if fred_candidate:
        candidates.append(fred_candidate)

    best_primary = _select_best_candidate(candidates, max_age_seconds=max_age)
    if best_primary and _candidate_is_fresh(best_primary, max_age):
        return [best_primary]

    tv_fetchers = []
    if quote_class == "treasury" and fetch_tradingview_treasury_candidate is not None:
        tv_fetchers.append(fetch_tradingview_treasury_candidate)
    elif quote_class == "commodity" and fetch_tradingview_commodity_candidate is not None:
        tv_fetchers.append(fetch_tradingview_commodity_candidate)

    for fetcher in tv_fetchers:
        try:
            tv_candidate = fetcher(name, ticker_symbol)
            if not tv_candidate:
                continue
            delay = quote_age_seconds(tv_candidate)
            if delay is not None and delay > max_age:
                tv_candidate = None
                continue
            tv_candidate = dict(tv_candidate)
            tv_candidate.update({
                "fallback_reason": "primary_stale" if best_primary else "primary_missing",
                "fallback_for_source": best_primary.get("source") if best_primary else None,
                "primary_age_seconds": quote_age_seconds(best_primary) if best_primary else None,
                "fallback_priority": True,
            })
            candidates.append(tv_candidate)
            # A verified-fresh TradingView quote is the configured preferred fallback.
            if delay is not None:
                return [tv_candidate]
        except Exception as e:
            print(f"[!] Fallback TradingView falhou para {ticker_symbol}: {e}")

    # Brapi, London e Twelve tendem a ser bons fallbacks para o painel.
    # Alpha entra por ultimo porque o plano gratuito e mais limitado.
    for fetcher in (_fetch_brapi_candidate, _fetch_lse_candidate, _fetch_twelve_candidate, _fetch_alpha_candidate):
        candidate = fetcher(name, ticker_symbol)
        if candidate:
            candidates.append(candidate)
            if _candidate_is_fresh(candidate, max_age):
                break
    return candidates


def _candidate_is_fresh(candidate, max_age_seconds):
    age = quote_age_seconds(candidate)
    return age is not None and age <= max_age_seconds


def _select_best_candidate(candidates, max_age_seconds=None):
    valid = [item for item in candidates if _finite_float(item.get("price")) is not None]
    if not valid:
        return None

    def score(item):
        age = quote_age_seconds(item)
        if age is None:
            age = 10**9
        source_bonus = {"Brapi": -10, "London Strategic Edge": -8, "Twelve Data": -5, "Yahoo Finance": 0, "Alpha Vantage": 20}.get(item.get("source"), 0)
        if item.get("fallback_priority") and age >= 10**9:
            freshness_rank = 1
        elif max_age_seconds is not None and age > max_age_seconds:
            freshness_rank = 2
        else:
            freshness_rank = 0
        return (freshness_rank, float(age) + source_bonus, item.get("source") != "Yahoo Finance")

    return sorted(valid, key=score)[0]


def _download_market_batches(tickers, batch_size=5):
    data_parts = []
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i:i + batch_size]
        print(f"[*] Baixando lote {i // batch_size + 1}: {', '.join(batch)}")
        batch_data = None
        for attempt in range(3):
            try:
                batch_data = yf.download(
                    batch,
                    period="5d",
                    interval="1m",
                    prepost=True,
                    group_by="ticker",
                    progress=False,
                    timeout=20,
                    threads=False,
                )
                if batch_data is not None and not batch_data.empty:
                    data_parts.append(batch_data)
                    break
            except Exception as e:
                print(f"[!] Lote {i // batch_size + 1} tentativa {attempt + 1} falhou: {e}")
                time.sleep(5)
        if batch_data is None or batch_data.empty:
            print(f"[!] Lote sem dados: {', '.join(batch)}")
        time.sleep(3)

    if not data_parts:
        return None
    return pd.concat(data_parts, axis=1)


def _latest_session_frame(ticker_df):
    """Retorna os candles da ultima data disponivel, evitando high/low de 5 dias."""
    clean_df = ticker_df.dropna(subset=["Close"]).copy()
    if clean_df.empty:
        return clean_df
    try:
        latest_date = clean_df.index[-1].date()
        session_df = clean_df[clean_df.index.date == latest_date]
        return session_df if not session_df.empty else clean_df.tail(1)
    except Exception:
        return clean_df.tail(1)


def _previous_session_close(ticker_df, latest_session_date):
    """Fechamento da sessao anterior ao ultimo candle, usado para variacao diaria."""
    clean_df = ticker_df.dropna(subset=["Close"]).copy()
    if clean_df.empty:
        return None
    try:
        previous_sessions = clean_df[clean_df.index.date < latest_session_date]
        if not previous_sessions.empty:
            return float(previous_sessions["Close"].iloc[-1])
    except Exception:
        pass

    try:
        daily_df = clean_df.resample("D").last().dropna(subset=["Close"])
        if len(daily_df) >= 2:
            return float(daily_df["Close"].iloc[-2])
    except Exception:
        pass
    return None


def _change_5m(ticker_df, last_price):
    clean_df = ticker_df.dropna(subset=["Close"]).copy()
    if clean_df.empty or len(clean_df) < 2:
        return None
    try:
        last_ts = clean_df.index[-1]
        target_ts = last_ts - pd.Timedelta(minutes=5)
        prior_df = clean_df[clean_df.index <= target_ts]
        if prior_df.empty:
            prior_price = float(clean_df["Close"].iloc[-2])
        else:
            prior_price = float(prior_df["Close"].iloc[-1])
        if prior_price <= 0:
            return None
        return ((float(last_price) - prior_price) / prior_price) * 100
    except Exception:
        return None


def fetch_global_data(save_file=True):
    # Estrutura de categorias e nomes amigáveis
    categories_config = {
        "📊 ÍNDICES": {
            "IBOV": "^BVSP",
            "S&P 500": "^GSPC",
            "NASDAQ": "^IXIC",
            "DOW JONES": "^DJI",
            "RUSSELL 2000": "^RUT",
            "NIKKEI 225": "^N225",
            "EURO STOXX 50": "^STOXX50E",
            "DAX": "^GDAXI",
            "FTSE 100": "^FTSE",
            "VIX": "^VIX"
        },
        "🌪️ VOLATILIDADE": {
            "VIX": "^VIX",
            "VXN": "^VXN",
            "GVZ": "^GVZ",
            "OVX": "^OVX",
            "VXEWZ": "^VXEWZ",
            "DVOL BTC": "DERIBIT:BTC-DVOL",
        },
        "💱 MOEDAS / FOREX": {
            "DXY (Dólar Index)": "DX-Y.NYB",
            "USDBRL (Comercial)": "BRL=X",
            "6L (Real CME)": "6L=F",
            "EURUSD": "EURUSD=X",
            "GBPUSD": "GBPUSD=X",
            "USDJPY": "JPY=X",
            "AUDUSD": "AUDUSD=X",
            "USDCAD": "CAD=X",
            "USDCHF": "CHF=X"
        },
        "🇺🇸 TREASURIES (YIELDS)": {
            "US 02Y (Yield)": "FRED:DGS2",
            "US 10Y (Yield)": "^TNX",
            "US 30Y (Yield)": "^TYX",
            "US 05Y (Yield)": "^FVX",
            "US 03M (Yield)": "^IRX"
        },
        "🌏 EMERGENTES & BRASIL": {
            "EEM (Emerging Markets)": "EEM",
            "EMB (EM Bonds)": "EMB",
            "EWZ (Brazil ETF)": "EWZ",
            "ILF (Latin America)": "ILF",
            "PETR4 (ADR)": "PBR",
            "VALE (ADR)": "VALE",
            "ITUB (ADR)": "ITUB",
            "BBD (ADR)": "BBD",
            "BDORY (ADR)": "BDORY",
            "EWZS (Brazil Small Cap ETF)": "EWZS"
        },
        "🇺🇸 ETFs SETORIAIS": {
            "SPY (S&P 500)": "SPY",
            "XOP (Oil & Gas)": "XOP",
            "XLE (Energy)": "XLE",
            "XLK (Tech)": "XLK",
            "XLP (Staples)": "XLP",
            "XLB (Materials)": "XLB",
            "XLI (Industrials)": "XLI",
            "XLV (Health)": "XLV",
            "XLRE (Real Estate)": "XLRE",
            "XBI (Biotech)": "XBI",
            "XLY (Consumer)": "XLY",
            "XLC (Comm)": "XLC"
        },
        "🛢️ COMMODITIES & CRIPTO": {
            "BRENT OIL": "BZ=F",
            "WTI OIL": "CL=F",
            "NATURAL GAS": "NG=F",
            "COPPER": "HG=F",
            "GOLD": "GC=F",
            "SILVER": "SI=F",
            "PLATINUM": "PL=F",
            "PALLADIUM": "PA=F",
            "BITCOIN": "BTC-USD",
            "ETHEREUM": "ETH-USD",
            "SOLANA": "SOL-USD"
        }
    }
    
    # 1. Coleta todos os tickers únicos
    all_tickers = []
    for cat in categories_config.values():
        all_tickers.extend([
            ticker for ticker in cat.values()
            if not str(ticker).startswith(("FRED:", "DERIBIT:"))
        ])
    all_tickers = list(set(all_tickers))
    
    print(f"[*] Buscando dados para {len(all_tickers)} ativos via yfinance...")
    
    # 2. Busca em mini-lotes com retentativa para reduzir rate limit no Streamlit Cloud
    data = _download_market_batches(all_tickers, batch_size=5)

    if data is None or data.empty:
        print("[!] Yahoo Finance retornou vazio. Tentando fallbacks por ativo.")
        data = None

    results = {
        "metadata": {
            "last_updated": datetime.now(BR_TZ).strftime("%H:%M:%S"),
            "full_timestamp": datetime.now(BR_TZ).isoformat(),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "timezone": "America/Sao_Paulo",
            "quote_router": "freshest_source",
            "sources": {},
        },
        "categories": {},
        "di_curve": [],
    }
    
    # 3. Processa os dados para cada categoria
    valid_data_count = 0
    for cat_name, symbols_map in categories_config.items():
        cat_results = []
        for name, ticker_symbol in symbols_map.items():
            try:
                if data is None:
                    ticker_df = None
                elif isinstance(data.columns, pd.MultiIndex):
                    if ticker_symbol not in set(data.columns.get_level_values(0)):
                        ticker_df = None
                    else:
                        ticker_df = data[ticker_symbol]
                elif ticker_symbol in data.columns:
                    ticker_df = data
                else:
                    ticker_df = None

                candidates = _quote_candidates(name, ticker_symbol, ticker_df)
                selected = _select_best_candidate(candidates)
                if not selected:
                    continue

                source = str(selected.get("source") or "unknown")
                results["metadata"]["sources"][source] = results["metadata"]["sources"].get(source, 0) + 1
                cat_results.append(selected)
                valid_data_count += 1
            except Exception as e:
                print(f"[!] Erro ao processar {name} ({ticker_symbol}): {e}")

        if cat_name == "💱 MOEDAS / FOREX":
            us_dbrl_item = next((item for item in cat_results if item.get("name") == "USDBRL (Comercial)"), None)
            brlusd_item = _derive_brlusd_candidate(us_dbrl_item)
            if brlusd_item:
                cat_results.insert(2, brlusd_item)
                results["metadata"]["sources"]["Derived from USDBRL"] = results["metadata"]["sources"].get("Derived from USDBRL", 0) + 1
                valid_data_count += 1
        
        results["categories"][cat_name] = cat_results

    if build_di_futuro_payload is not None:
        try:
            di_payload = build_di_futuro_payload()
            all_di_quotes = extract_di_contracts(di_payload)
            principal_symbols = {
                str(item.get("symbol") or "").upper()
                for item in (di_payload.get("principais") or [])
                if isinstance(item, dict)
            }
            di_quotes = [item for item in all_di_quotes if item.get("symbol") in principal_symbols] or all_di_quotes
            if all_di_quotes:
                results["categories"]["🇧🇷 DI FUTURO"] = di_quotes
                results["di_curve"] = all_di_quotes
                results["metadata"]["di_futuro_br"] = {
                    "updated_at": di_payload.get("updated_at"),
                    "source": di_payload.get("source"),
                    "contracts": len(all_di_quotes),
                    "display_contracts": len(di_quotes),
                    "fresh_contracts": sum(item.get("market_status") == "fresh" for item in all_di_quotes),
                    "stale_contracts": sum(item.get("market_status") == "stale" for item in all_di_quotes),
                    "unknown_timestamp_contracts": sum(item.get("market_status") == "unknown" for item in all_di_quotes),
                    "errors": di_payload.get("errors", []),
                }
                results["metadata"]["sources"][di_payload.get("source", "DI Futuro")] = len(all_di_quotes)
                print(f"[+] DI Futuro BR: {len(all_di_quotes)} contratos carregados; {len(di_quotes)} pontos principais no painel.")
        except Exception as e:
            print(f"[!] Erro ao carregar DI Futuro BR: {e}")
            
    # Só salva se tivermos dados mínimos (ex: pelo menos 5 ativos válidos)
    if valid_data_count > 5:
        if save_file:
            with open("mercados_globais.json", "w", encoding="utf-8") as f:
                json.dump(results, f, ensure_ascii=False)
        print(f"[+] Sucesso: {valid_data_count} ativos atualizados.")
        return results
    else:
        print("[!] Erro: Poucos dados válidos recebidos. Abortando salvamento para proteger dados antigos.")
        return None


if __name__ == "__main__":
    fetch_global_data()
