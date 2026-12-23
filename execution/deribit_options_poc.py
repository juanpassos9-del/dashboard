"""Read-only Deribit options coverage and freshness proof of concept."""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import requests
import websocket


REST_BASE = "https://www.deribit.com/api/v2/public/"
WS_URL = "wss://www.deribit.com/ws/api/v2"
ASSETS = ("BTC", "ETH")


def _api_result(method: str, params: dict[str, Any], *, session=requests) -> list[dict[str, Any]]:
    response = session.get(f"{REST_BASE}{method}", params=params, timeout=15)
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(f"Deribit {method}: {payload['error']}")
    result = payload.get("result")
    if not isinstance(result, list):
        raise RuntimeError(f"Deribit {method} returned an unexpected payload")
    return result


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _age_seconds(timestamp_ms: Any, now_ms: float) -> float | None:
    if not _finite(timestamp_ms):
        return None
    return max(0.0, (now_ms - float(timestamp_ms)) / 1000.0)


def _summarize_asset(asset: str, *, session=requests, now_ms: float | None = None) -> dict[str, Any]:
    now_ms = now_ms if now_ms is not None else time.time() * 1000
    instruments = _api_result(
        "get_instruments",
        {"currency": asset, "kind": "option", "expired": "false"},
        session=session,
    )
    summaries = _api_result(
        "get_book_summary_by_currency",
        {"currency": asset, "kind": "option"},
        session=session,
    )

    active = [row for row in instruments if row.get("state") == "open" and row.get("is_active", True)]
    expiries = sorted({row.get("expiration_timestamp") for row in active if row.get("expiration_timestamp")})
    by_name = {row.get("instrument_name"): row for row in active}
    matched = [row for row in summaries if row.get("instrument_name") in by_name]
    valid_bid_ask = [
        row for row in matched
        if _finite(row.get("bid_price")) and _finite(row.get("ask_price"))
        and float(row["bid_price"]) > 0 and float(row["ask_price"]) >= float(row["bid_price"])
    ]
    valid_mark_iv = [row for row in matched if _finite(row.get("mark_iv")) and float(row["mark_iv"]) > 0]
    summary_by_name = {row.get("instrument_name"): row for row in matched}
    valid_quote_names = {row.get("instrument_name") for row in valid_bid_ask}
    expiry_coverage: dict[str, dict[str, int]] = defaultdict(lambda: {"listed": 0, "quoted": 0})
    moneyness_coverage = {"atm_within_2pct": 0, "otm_put_below_minus_2pct": 0, "otm_call_above_plus_2pct": 0}
    for instrument in active:
        name = instrument.get("instrument_name")
        expiry_coverage[str(instrument.get("expiration_timestamp", "unknown"))]["listed"] += 1
        if name not in valid_quote_names:
            continue
        expiry_coverage[str(instrument.get("expiration_timestamp", "unknown"))]["quoted"] += 1
        summary = summary_by_name.get(name, {})
        strike = instrument.get("strike")
        forward_proxy = summary.get("underlying_price")
        if not (_finite(strike) and _finite(forward_proxy)) or float(strike) <= 0 or float(forward_proxy) <= 0:
            continue
        log_moneyness = math.log(float(strike) / float(forward_proxy))
        option_type = instrument.get("option_type")
        if abs(log_moneyness) <= 0.02:
            moneyness_coverage["atm_within_2pct"] += 1
        elif log_moneyness < -0.02 and option_type == "put":
            moneyness_coverage["otm_put_below_minus_2pct"] += 1
        elif log_moneyness > 0.02 and option_type == "call":
            moneyness_coverage["otm_call_above_plus_2pct"] += 1
    fresh_ages = [
        age for row in matched
        if (age := _age_seconds(row.get("creation_timestamp"), now_ms)) is not None
    ]

    return {
        "asset": asset,
        "active_instruments": len(active),
        "active_expiries": len(expiries),
        "summary_rows": len(summaries),
        "summary_rows_matching_active": len(matched),
        "bid_ask_valid_rows": len(valid_bid_ask),
        "bid_ask_valid_pct_of_matched": round(100 * len(valid_bid_ask) / len(matched), 2) if matched else None,
        "positive_mark_iv_rows": len(valid_mark_iv),
        "mark_iv_coverage_pct_of_matched": round(100 * len(valid_mark_iv) / len(matched), 2) if matched else None,
        "valid_bid_ask_by_expiry": dict(sorted(expiry_coverage.items())),
        "valid_bid_ask_moneyness_counts": moneyness_coverage,
        "summary_age_seconds": {
            "min": round(min(fresh_ages), 2) if fresh_ages else None,
            "median": round(sorted(fresh_ages)[len(fresh_ages) // 2], 2) if fresh_ages else None,
            "max": round(max(fresh_ages), 2) if fresh_ages else None,
            "timestamp_field": "creation_timestamp (provider field; freshness semantics require further confirmation)",
        },
        "contract_types": sorted({row.get("instrument_type", "unknown") for row in active}),
        "settlement_currencies": sorted({row.get("settlement_currency", "unknown") for row in active}),
        "warnings": [
            "REST snapshot is a point-in-time sample, not a latency SLA.",
            "Provider mark_iv is reported in volatility points; normalize to decimal before model calculations.",
            "Option premiums may be denominated and settled in the underlying asset; do not treat them as USD premiums.",
        ],
    }


def _probe_websocket(assets: tuple[str, ...], duration_seconds: float) -> dict[str, Any]:
    channels = [f"markprice.options.{asset.lower()}_usd" for asset in assets]
    channels += [f"deribit_volatility_index.{asset.lower()}_usd" for asset in assets]
    ws = websocket.create_connection(WS_URL, timeout=3)
    try:
        ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "public/subscribe", "params": {"channels": channels}}))
        deadline = time.monotonic() + max(0.5, duration_seconds)
        subscription_ack = False
        frames = 0
        option_rows = 0
        channel_counts: dict[str, int] = {}
        provider_ages: list[float] = []
        while time.monotonic() < deadline:
            try:
                message = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if message.get("id") == 1:
                if message.get("error"):
                    raise RuntimeError(f"Deribit WebSocket subscription failed: {message['error']}")
                subscription_ack = True
                continue
            params = message.get("params") or {}
            channel = params.get("channel", "unknown")
            data = params.get("data")
            frames += 1
            channel_counts[channel] = channel_counts.get(channel, 0) + 1
            rows = data if isinstance(data, list) else [data]
            if "markprice.options." in channel:
                option_rows += sum(1 for row in rows if isinstance(row, dict))
            for row in rows:
                if isinstance(row, dict):
                    age = _age_seconds(row.get("timestamp"), time.time() * 1000)
                    if age is not None:
                        provider_ages.append(age)
        return {
            "connected": True,
            "subscription_acknowledged": subscription_ack,
            "duration_seconds": round(duration_seconds, 2),
            "frames_received": frames,
            "option_mark_rows_received": option_rows,
            "frames_by_channel": channel_counts,
            "provider_timestamp_age_seconds": {
                "min": round(min(provider_ages), 3) if provider_ages else None,
                "median": round(sorted(provider_ages)[len(provider_ages) // 2], 3) if provider_ages else None,
                "max": round(max(provider_ages), 3) if provider_ages else None,
                "sample_count": len(provider_ages),
            },
            "limitations": [
                "Short observation window; a quiet market/channel can produce few messages.",
                "The aggregate markprice channel carries mark IV and mark price, not a complete bid/ask chain with all Greeks.",
            ],
        }
    finally:
        ws.close()


def run_poc(*, ws_seconds: float = 8.0, include_websocket: bool = True) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    assets = [_summarize_asset(asset) for asset in ASSETS]
    ws_report = _probe_websocket(ASSETS, ws_seconds) if include_websocket else {"skipped": True}
    return {
        "provider": "Deribit public API",
        "mode": "read-only proof of concept; no persistence, no dashboard integration",
        "started_at_utc": started.isoformat(),
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "assets": assets,
        "websocket": ws_report,
        "decision": "coverage and freshness sample only; not a production quality approval",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ws-seconds", type=float, default=8.0)
    parser.add_argument("--skip-websocket", action="store_true")
    args = parser.parse_args()
    report = run_poc(ws_seconds=args.ws_seconds, include_websocket=not args.skip_websocket)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
