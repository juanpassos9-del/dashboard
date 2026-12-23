"""Deribit BTC/ETH options collection and atomic snapshot publication."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import websocket

from execution.deribit_options_poc import REST_BASE, WS_URL
from execution.volatility_math import implied_volatility_inverse

LOG = logging.getLogger("vie.pipeline")
ASSETS = ("BTC", "ETH")
STALE_AFTER_SECONDS = 60.0
SCHEMA_SQLITE = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS vie_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    asset TEXT NOT NULL,
    received_at TEXT NOT NULL,
    source_timestamp TEXT,
    status TEXT NOT NULL,
    instrument_count INTEGER NOT NULL,
    quote_count INTEGER NOT NULL,
    raw_payload TEXT NOT NULL,
    quality_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vie_option_quotes (
    provider TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES vie_snapshots(snapshot_id),
    instrument_id TEXT NOT NULL,
    instrument_name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    option_type TEXT,
    strike REAL,
    expiration TEXT,
    time_to_expiration_seconds REAL,
    days_to_expiration REAL,
    underlying_price REAL,
    forward_price REAL,
    bid_price REAL,
    ask_price REAL,
    mid_price REAL,
    mark_price REAL,
    bid_iv REAL,
    ask_iv REAL,
    mid_iv REAL,
    mark_iv REAL,
    provider_mark_iv_raw REAL,
    provider_mark_iv_unit TEXT,
    delta REAL,
    volume REAL,
    open_interest REAL,
    contract_multiplier REAL,
    quote_currency TEXT,
    settlement_currency TEXT,
    exercise_style TEXT,
    settlement_type TEXT,
    risk_free_rate REAL,
    dividend_yield REAL,
    source_timestamp TEXT,
    received_at TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    data_age_seconds REAL,
    quality_score INTEGER,
    quality_flags TEXT NOT NULL,
    iv_source TEXT,
    PRIMARY KEY (provider, instrument_id)
);
CREATE INDEX IF NOT EXISTS idx_vie_quotes_asset_expiry
    ON vie_option_quotes(symbol, expiration, snapshot_id);
CREATE TABLE IF NOT EXISTS vie_raw_latest (
    asset TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    received_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vie_latest (
    asset TEXT NOT NULL,
    provider TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES vie_snapshots(snapshot_id),
    published_at TEXT NOT NULL,
    PRIMARY KEY (asset, provider)
);
CREATE TABLE IF NOT EXISTS vie_worker_lease (
    name TEXT PRIMARY KEY,
    worker_id TEXT NOT NULL,
    lease_until_epoch REAL NOT NULL
);
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_ms(value: Any) -> str | None:
    try:
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp <= 0:
            return None
        return datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _iv_decimal(value: Any, unit: str) -> float | None:
    parsed = _number(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed / 100.0 if unit == "volatility_points" else parsed


def _request(method: str, params: dict[str, Any], session=requests) -> list[dict[str, Any]]:
    response = session.get(f"{REST_BASE}{method}", params=params, timeout=15)
    response.raise_for_status()
    body = response.json()
    if body.get("error") or not isinstance(body.get("result"), list):
        raise RuntimeError(f"Deribit {method} returned an invalid response")
    return body["result"]


class DeribitProvider:
    def __init__(self, session=requests):
        self.session = session

    def fetch_chain(self, asset: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        instruments = _request("get_instruments", {
            "currency": asset, "kind": "option", "expired": "false",
        }, self.session)
        summaries = _request("get_book_summary_by_currency", {
            "currency": asset, "kind": "option",
        }, self.session)
        return instruments, summaries

    def fetch_index_price(self, asset: str) -> float:
        response = self.session.get(
            f"{REST_BASE}get_index_price", params={"index_name": f"{asset.lower()}_usd"}, timeout=10,
        )
        response.raise_for_status()
        body = response.json()
        value = _number((body.get("result") or {}).get("index_price"))
        if value is None or value <= 0:
            raise RuntimeError(f"Deribit index price unavailable for {asset}")
        return value

    def fetch_index_history(self, asset: str) -> list[list[float]]:
        response = self.session.get(
            f"{REST_BASE}get_index_chart_data",
            params={"index_name": f"{asset.lower()}_usd", "range": "1m"},
            timeout=15,
        )
        response.raise_for_status()
        body = response.json()
        result = body.get("result")
        if not isinstance(result, list):
            raise RuntimeError(f"Deribit index history unavailable for {asset}")
        return result


def normalize_chain(
    asset: str,
    instruments: list[dict[str, Any]],
    summaries: list[dict[str, Any]],
    ws_marks: dict[str, dict[str, Any]],
    *,
    received_at: datetime | None = None,
    index_price: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    received_at = received_at or _utc_now()
    received_ms = received_at.timestamp() * 1000
    summary_by_name = {row.get("instrument_name"): row for row in summaries}
    normalized: list[dict[str, Any]] = []
    rejected = {"not_open": 0, "missing_summary": 0, "missing_strike_or_expiry": 0}
    for instrument in instruments:
        name = instrument.get("instrument_name")
        if instrument.get("state") != "open" or not instrument.get("is_active", True):
            rejected["not_open"] += 1
            continue
        summary = summary_by_name.get(name)
        if summary is None:
            rejected["missing_summary"] += 1
            continue
        strike = _number(instrument.get("strike"))
        expiration_ms = _number(instrument.get("expiration_timestamp"))
        if strike is None or expiration_ms is None or strike <= 0:
            rejected["missing_strike_or_expiry"] += 1
            continue
        expiration = _iso_ms(expiration_ms)
        ttl = max(0.0, (expiration_ms - received_ms) / 1000.0)
        bid = _number(summary.get("bid_price"))
        ask = _number(summary.get("ask_price"))
        mark = _number(summary.get("mark_price"))
        forward = _number(summary.get("underlying_price"))
        ws_mark = ws_marks.get(name, {})
        ws_ts = _number(ws_mark.get("timestamp"))
        rest_ts = _number(summary.get("creation_timestamp"))
        source_ts = ws_ts or rest_ts
        source_age = max(0.0, (received_ms - source_ts) / 1000.0) if source_ts else None
        if _number(ws_mark.get("iv")) is not None:
            mark_iv = _iv_decimal(ws_mark.get("iv"), "decimal")
            iv_source = "deribit_ws_iv_decimal"
        else:
            mark_iv = _iv_decimal(summary.get("mark_iv"), "volatility_points")
            iv_source = "deribit_rest_mark_iv_points" if mark_iv is not None else None
        flags: list[str] = []
        if bid is None or ask is None or bid <= 0 or ask <= 0:
            flags.append("bid_ask_missing")
        elif ask < bid:
            flags.append("crossed_market")
        if source_age is None:
            flags.append("source_timestamp_missing")
        elif source_age > STALE_AFTER_SECONDS:
            flags.append("stale_quote")
        if mark_iv is None:
            flags.append("mark_iv_missing")
        if instrument.get("instrument_type") == "reversed":
            flags.append("inverse_contract_underlying_settlement")
        mid = (bid + ask) / 2 if bid is not None and ask is not None and bid > 0 and ask >= bid else None
        time_years = ttl / (365.0 * 86400.0)
        use_inverse_model = instrument.get("instrument_type") == "reversed" and instrument.get("quote_currency") == asset
        model_inputs = (index_price, forward, strike, time_years)
        if use_inverse_model and all(value is not None and value > 0 for value in model_inputs):
            bid_iv = implied_volatility_inverse(instrument.get("option_type"), bid, index_price, forward, strike, time_years)
            ask_iv = implied_volatility_inverse(instrument.get("option_type"), ask, index_price, forward, strike, time_years)
            mid_iv = implied_volatility_inverse(instrument.get("option_type"), mid, index_price, forward, strike, time_years)
        else:
            bid_iv = ask_iv = mid_iv = None
        if mid_iv is None:
            flags.append("mid_iv_unavailable_or_out_of_model_bounds")
        quality_score = max(0, 100 - 35 * ("bid_ask_missing" in flags or "crossed_market" in flags)
                            - 30 * ("stale_quote" in flags) - 15 * ("mark_iv_missing" in flags)
                            - 10 * ("source_timestamp_missing" in flags))
        normalized.append({
            "instrument_id": str(instrument.get("instrument_id") or name),
            "instrument_name": name,
            "symbol": asset,
            "option_type": instrument.get("option_type"),
            "strike": strike,
            "expiration": expiration,
            "time_to_expiration_seconds": ttl,
            "days_to_expiration": ttl / 86400,
            "underlying_price": index_price,
            "forward_price": forward,
            "bid_price": bid,
            "ask_price": ask,
            "mid_price": mid,
            "mark_price": mark,
            "bid_iv": bid_iv,
            "ask_iv": ask_iv,
            "mid_iv": mid_iv,
            "mark_iv": mark_iv,
            "provider_mark_iv_raw": _number(ws_mark.get("iv")) if iv_source == "deribit_ws_iv_decimal" else _number(summary.get("mark_iv")),
            "provider_mark_iv_unit": "decimal" if iv_source == "deribit_ws_iv_decimal" else "volatility_points" if iv_source else None,
            "delta": None,
            "volume": _number(summary.get("volume_realtime", summary.get("volume"))),
            "open_interest": _number(summary.get("open_interest")),
            "contract_multiplier": _number(instrument.get("contract_size")),
            "quote_currency": instrument.get("quote_currency"),
            "settlement_currency": instrument.get("settlement_currency"),
            "exercise_style": "european",
            "settlement_type": instrument.get("instrument_type"),
            "risk_free_rate": math.log(forward / index_price) / time_years if index_price and forward and time_years > 0 else None,
            "dividend_yield": None,
            "source_timestamp": _iso_ms(source_ts),
            "received_at": received_at.isoformat(),
            "processed_at": _utc_now().isoformat(),
            "data_age_seconds": source_age,
            "quality_score": int(quality_score),
            "quality_flags": flags,
            "iv_source": iv_source,
        })
    valid = [row for row in normalized if not any(flag in row["quality_flags"] for flag in ("bid_ask_missing", "crossed_market", "stale_quote", "mark_iv_missing"))]
    quality = {
        "active_instruments": len(instruments),
        "normalized_quotes": len(normalized),
        "quality_valid_quotes": len(valid),
        "fresh_quotes": sum(row["data_age_seconds"] is not None and row["data_age_seconds"] <= STALE_AFTER_SECONDS for row in normalized),
        "rejected": rejected,
        "mark_iv_source_counts": {
            "websocket_decimal": sum(row["iv_source"] == "deribit_ws_iv_decimal" for row in normalized),
            "rest_points_converted": sum(row["iv_source"] == "deribit_rest_mark_iv_points" for row in normalized),
        },
        "internal_bid_ask_iv_coverage": sum(row["mid_iv"] is not None for row in normalized),
    }
    return normalized, quality


def _sqlite_connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA_SQLITE)
    quote_columns = {row[1] for row in connection.execute("PRAGMA table_info(vie_option_quotes)")}
    if "provider" not in quote_columns:
        connection.execute("ALTER TABLE vie_option_quotes ADD COLUMN provider TEXT NOT NULL DEFAULT 'Deribit'")
    if "provider_mark_iv_raw" not in quote_columns:
        connection.execute("ALTER TABLE vie_option_quotes ADD COLUMN provider_mark_iv_raw REAL")
    if "provider_mark_iv_unit" not in quote_columns:
        connection.execute("ALTER TABLE vie_option_quotes ADD COLUMN provider_mark_iv_unit TEXT")
    connection.commit()
    return connection


class SQLiteStore:
    def __init__(self, path: str | Path):
        self.connection = _sqlite_connect(path)

    def claim_worker(self, worker_id: str, lease_seconds: int = 45) -> bool:
        now = time.time()
        with self.connection:
            self.connection.execute(
                "INSERT INTO vie_worker_lease(name, worker_id, lease_until_epoch) VALUES('collector', ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET worker_id=excluded.worker_id, lease_until_epoch=excluded.lease_until_epoch "
                "WHERE vie_worker_lease.lease_until_epoch < ? OR vie_worker_lease.worker_id = excluded.worker_id",
                (worker_id, now + lease_seconds, now),
            )
        row = self.connection.execute("SELECT worker_id FROM vie_worker_lease WHERE name='collector'").fetchone()
        return bool(row and row["worker_id"] == worker_id)

    def heartbeat(self, worker_id: str, lease_seconds: int = 45) -> bool:
        with self.connection:
            cursor = self.connection.execute(
                "UPDATE vie_worker_lease SET lease_until_epoch=? WHERE name='collector' AND worker_id=?",
                (time.time() + lease_seconds, worker_id),
            )
        return cursor.rowcount == 1

    def release_worker(self, worker_id: str) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM vie_worker_lease WHERE name='collector' AND worker_id=?", (worker_id,))

    def publish(self, asset: str, rows: list[dict[str, Any]], raw_payload: dict[str, Any], quality: dict[str, Any], source_timestamp: str | None) -> str:
        snapshot_id = str(uuid.uuid4())
        now = _utc_now().isoformat()
        raw_text = json.dumps(raw_payload, separators=(",", ":"))
        snapshot_metadata = {"raw_payload_bytes": len(raw_text.encode("utf-8")), "raw_retention": "latest_per_asset"}
        quote_columns = ["provider", "snapshot_id", *rows[0].keys()] if rows else []
        placeholders = ",".join("?" for _ in quote_columns)
        names = ",".join(quote_columns)
        with self.connection:
            self.connection.execute(
                "INSERT INTO vie_snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, "Deribit", asset, now, source_timestamp, "LIVE" if quality.get("fresh_quotes", 0) else "STALE", quality["active_instruments"],
                 len(rows), json.dumps(snapshot_metadata, separators=(",", ":")), json.dumps(quality, separators=(",", ":"))),
            )
            if rows:
                self.connection.execute("DELETE FROM vie_option_quotes WHERE provider='Deribit' AND symbol=?", (asset,))
                values = []
                for row in rows:
                    values.append(("Deribit", snapshot_id, *[json.dumps(row[col]) if col == "quality_flags" else row[col] for col in row]))
                self.connection.executemany(
                    f"INSERT INTO vie_option_quotes({names}) VALUES({placeholders})", values,
                )
                self.connection.execute(
                    "INSERT INTO vie_raw_latest(asset,provider,received_at,payload) VALUES(?,?,?,?) "
                    "ON CONFLICT(asset) DO UPDATE SET provider=excluded.provider,received_at=excluded.received_at,payload=excluded.payload",
                    (asset, "Deribit", now, raw_text),
                )
            self.connection.execute(
                "INSERT INTO vie_latest(asset, provider, snapshot_id, published_at) VALUES(?,?,?,?) "
                "ON CONFLICT(asset,provider) DO UPDATE SET snapshot_id=excluded.snapshot_id,published_at=excluded.published_at",
                (asset, "Deribit", snapshot_id, now),
            )
        return snapshot_id

    def close(self) -> None:
        self.connection.close()


class SupabaseStore:
    def __init__(self):
        from execution.app_state_sync import get_service_client
        self.client = get_service_client()
        self.worker_id = str(uuid.uuid4())

    def claim_worker(self, worker_id: str, lease_seconds: int = 45) -> bool:
        response = self.client.rpc("claim_vie_worker", {"p_worker_id": worker_id, "p_lease_seconds": lease_seconds}).execute()
        return bool(response.data)

    def heartbeat(self, worker_id: str, lease_seconds: int = 45) -> bool:
        response = self.client.rpc("heartbeat_vie_worker", {"p_worker_id": worker_id, "p_lease_seconds": lease_seconds}).execute()
        return bool(response.data)

    def release_worker(self, worker_id: str) -> None:
        self.client.rpc("release_vie_worker", {"p_worker_id": worker_id}).execute()

    def publish(self, asset: str, rows: list[dict[str, Any]], raw_payload: dict[str, Any], quality: dict[str, Any], source_timestamp: str | None) -> str:
        snapshot_id = str(uuid.uuid4())
        payload = {
            "snapshot_id": snapshot_id,
            "provider": "Deribit",
            "asset": asset,
            "received_at": _utc_now().isoformat(),
            "source_timestamp": source_timestamp,
            "status": "LIVE" if quality.get("fresh_quotes", 0) else "STALE",
            "instrument_count": quality["active_instruments"],
            "quote_count": len(rows),
            "raw_payload": {"storage": "latest_per_asset", "raw_payload_bytes": len(json.dumps(raw_payload, separators=(",", ":")).encode("utf-8"))},
            "quality": quality,
            "quotes": rows,
            "raw_latest": raw_payload,
        }
        self.client.rpc("publish_vie_snapshot", {"p_snapshot": payload}).execute()
        return snapshot_id


def _ws_frame_data(message: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    params = message.get("params") or {}
    channel = params.get("channel", "")
    raw_data = params.get("data")
    rows = raw_data if isinstance(raw_data, list) else [raw_data]
    return channel, [row for row in rows if isinstance(row, dict)]


def run_worker(
    store: Any,
    *,
    duration_seconds: float | None = None,
    reconcile_seconds: float = 60,
    publish_seconds: float = 60,
    provider: DeribitProvider | None = None,
    ws_factory=websocket.create_connection,
) -> None:
    provider = provider or DeribitProvider()
    worker_id = str(uuid.uuid4())
    if not store.claim_worker(worker_id):
        raise RuntimeError("Outro worker VIE já possui o lease do coletor")
    start = time.monotonic()
    next_reconcile = 0.0
    next_publish = 0.0
    backoff = 1.0
    next_heartbeat = start
    instruments: dict[str, list[dict[str, Any]]] = {}
    summaries: dict[str, list[dict[str, Any]]] = {}
    index_prices: dict[str, float | None] = {asset: None for asset in ASSETS}
    marks: dict[str, dict[str, dict[str, Any]]] = {asset: {} for asset in ASSETS}
    ws = None
    try:
        while duration_seconds is None or time.monotonic() - start < duration_seconds:
            now = time.monotonic()
            if now >= next_heartbeat:
                if not store.heartbeat(worker_id):
                    raise RuntimeError("Lease do worker VIE perdido; encerrando para evitar coleta duplicada")
                next_heartbeat = now + 15
            if ws is None:
                try:
                    ws = ws_factory(WS_URL, timeout=1)
                    channels = [f"markprice.options.{asset.lower()}_usd" for asset in ASSETS]
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "public/subscribe", "params": {"channels": channels}}))
                    backoff = 1.0
                except Exception:
                    LOG.exception("Deribit WebSocket connect failed")
                    if ws:
                        try:
                            ws.close()
                        except Exception:
                            pass
                    ws = None
                    time.sleep(min(30.0, backoff) + random.uniform(0, 0.5))
                    backoff = min(30.0, backoff * 2)
                    continue
            if now >= next_reconcile:
                for asset in ASSETS:
                    try:
                        instruments[asset], summaries[asset] = provider.fetch_chain(asset)
                        index_prices[asset] = provider.fetch_index_price(asset)
                    except Exception:
                        LOG.exception("Deribit REST reconciliation failed for %s; keeping last snapshot", asset)
                next_reconcile = now + reconcile_seconds
            try:
                message = json.loads(ws.recv())
                channel, data = _ws_frame_data(message)
                if channel.startswith("markprice.options."):
                    asset = "BTC" if ".btc_" in channel else "ETH" if ".eth_" in channel else None
                    if asset:
                        for row in data:
                            name = row.get("instrument_name")
                            if name:
                                marks[asset][name] = row
            except websocket.WebSocketTimeoutException:
                pass
            except Exception:
                LOG.exception("Deribit WebSocket receive failed; reconnecting")
                try:
                    ws.close()
                except Exception:
                    pass
                ws = None
                time.sleep(min(5.0, backoff) + random.uniform(0, 0.5))
                backoff = min(30.0, backoff * 2)
                continue
            now = time.monotonic()
            if now >= next_publish and all(instruments.get(asset) and summaries.get(asset) for asset in ASSETS):
                for asset in ASSETS:
                    rows, quality = normalize_chain(asset, instruments[asset], summaries[asset], marks[asset], index_price=index_prices[asset])
                    source_ts = max((r["source_timestamp"] for r in rows if r["source_timestamp"]), default=None)
                    raw = {"instruments": instruments[asset], "summaries": summaries[asset], "ws_marks": marks[asset]}
                    snapshot_id = store.publish(asset, rows, raw, quality, source_ts)
                    LOG.info("published asset=%s snapshot=%s contracts=%s valid=%s", asset, snapshot_id, len(rows), quality["quality_valid_quotes"])
                next_publish = now + publish_seconds
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        close = getattr(store, "close", None)
        release = getattr(store, "release_worker", None)
        if callable(release):
            try:
                release(worker_id)
            except Exception:
                LOG.exception("Could not release VIE worker lease")
        if callable(close):
            close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage", choices=("sqlite", "supabase"), default="sqlite")
    parser.add_argument("--sqlite-path", default=os.path.join(".tmp", "volatility", "vie.sqlite3"))
    parser.add_argument("--duration-seconds", type=float, default=60.0, help="Stop after this period (default 60s); use a negative value only for an explicitly continuous run")
    parser.add_argument("--reconcile-seconds", type=float, default=60)
    parser.add_argument("--publish-seconds", type=float, default=60)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO), format="%(asctime)s %(levelname)s %(message)s")
    store = SQLiteStore(args.sqlite_path) if args.storage == "sqlite" else SupabaseStore()
    run_worker(store, duration_seconds=None if args.duration_seconds < 0 else args.duration_seconds,
               reconcile_seconds=args.reconcile_seconds, publish_seconds=args.publish_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
