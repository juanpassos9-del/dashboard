from datetime import datetime, timezone

import pytest

from execution.volatility_pipeline import SQLiteStore, normalize_chain


def _chain():
    instruments = [{
        "instrument_id": 7,
        "instrument_name": "BTC-TEST-50000-C",
        "state": "open",
        "is_active": True,
        "strike": 50_000,
        "expiration_timestamp": 1_100_000,
        "option_type": "call",
        "instrument_type": "reversed",
        "settlement_currency": "BTC",
        "quote_currency": "BTC",
        "contract_size": 1,
    }]
    summaries = [{
        "instrument_name": "BTC-TEST-50000-C",
        "bid_price": 0.01,
        "ask_price": 0.02,
        "mark_price": 0.015,
        "mark_iv": 97.0,
        "underlying_price": 50_000,
        "volume_realtime": 2,
        "open_interest": 10,
        "interest_rate": 0,
        "creation_timestamp": 999_000,
    }]
    return instruments, summaries


def test_normalize_chain_prefers_ws_decimal_iv_and_preserves_inverse_currency():
    instruments, summaries = _chain()
    now = datetime.fromtimestamp(1_000, timezone.utc)
    rows, quality = normalize_chain(
        "BTC", instruments, summaries,
        {"BTC-TEST-50000-C": {"iv": 0.95, "timestamp": 999_500}},
        received_at=now,
    )
    assert rows[0]["mark_iv"] == 0.95
    assert rows[0]["iv_source"] == "deribit_ws_iv_decimal"
    assert rows[0]["settlement_currency"] == "BTC"
    assert rows[0]["mid_price"] == 0.015
    assert rows[0]["time_to_expiration_seconds"] == 100
    assert "inverse_contract_underlying_settlement" in rows[0]["quality_flags"]
    assert quality["fresh_quotes"] == 1


def test_normalize_chain_converts_rest_iv_points_to_decimal():
    instruments, summaries = _chain()
    rows, _ = normalize_chain(
        "BTC", instruments, summaries, {},
        received_at=datetime.fromtimestamp(1_000, timezone.utc),
    )
    assert rows[0]["mark_iv"] == 0.97
    assert rows[0]["iv_source"] == "deribit_rest_mark_iv_points"


def test_sqlite_publish_is_atomic_and_updates_latest(tmp_path):
    instruments, summaries = _chain()
    rows, quality = normalize_chain(
        "BTC", instruments, summaries, {},
        received_at=datetime.fromtimestamp(1_000, timezone.utc),
    )
    store = SQLiteStore(tmp_path / "vie.sqlite3")
    sid = store.publish("BTC", rows, {"instruments": instruments, "summaries": summaries}, quality, rows[0]["source_timestamp"])
    assert store.connection.execute("select count(*) from vie_snapshots").fetchone()[0] == 1
    assert store.connection.execute("select count(*) from vie_option_quotes where snapshot_id=?", (sid,)).fetchone()[0] == 1
    assert store.connection.execute("select snapshot_id from vie_latest where asset='BTC'").fetchone()[0] == sid
    store.close()


def test_sqlite_worker_lease_rejects_second_worker_and_releases(tmp_path):
    store = SQLiteStore(tmp_path / "vie.sqlite3")
    assert store.claim_worker("worker-a") is True
    assert store.claim_worker("worker-b") is False
    assert store.heartbeat("worker-a") is True
    store.release_worker("worker-a")
    assert store.claim_worker("worker-b") is True
    store.close()


def test_sqlite_publish_rolls_back_snapshot_if_quote_insert_fails(tmp_path):
    store = SQLiteStore(tmp_path / "vie.sqlite3")
    with pytest.raises(Exception):
        store.publish("BTC", [{"unknown_column": 1}], {}, {"active_instruments": 1}, None)
    assert store.connection.execute("select count(*) from vie_snapshots").fetchone()[0] == 0
    store.close()
