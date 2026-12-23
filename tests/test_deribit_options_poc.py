from execution.deribit_options_poc import _age_seconds, _summarize_asset


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _Session:
    def get(self, url, *, params, timeout):
        if url.endswith("get_instruments"):
            return _Response({"result": [
                {"instrument_name": "BTC-X-C", "state": "open", "is_active": True,
                 "expiration_timestamp": 2_000, "instrument_type": "reversed", "settlement_currency": "BTC"},
                {"instrument_name": "BTC-Y-P", "state": "open", "is_active": True,
                 "expiration_timestamp": 3_000, "instrument_type": "reversed", "settlement_currency": "BTC"},
            ]})
        return _Response({"result": [
            {"instrument_name": "BTC-X-C", "bid_price": 0.01, "ask_price": 0.02,
             "mark_iv": 62.0, "creation_timestamp": 1_900},
            {"instrument_name": "BTC-Y-P", "bid_price": 0.03, "ask_price": 0.02,
             "mark_iv": None, "creation_timestamp": 1_800},
            {"instrument_name": "BTC-OLD-C", "bid_price": 0.01, "ask_price": 0.02,
             "mark_iv": 50.0, "creation_timestamp": 1_900},
        ]})


def test_summary_reports_coverage_and_rejects_crossed_or_unknown_rows():
    result = _summarize_asset("BTC", session=_Session(), now_ms=2_000)
    assert result["active_instruments"] == 2
    assert result["active_expiries"] == 2
    assert result["summary_rows_matching_active"] == 2
    assert result["bid_ask_valid_rows"] == 1
    assert result["positive_mark_iv_rows"] == 1
    assert result["summary_age_seconds"]["min"] == 0.1


def test_age_rejects_missing_and_future_timestamps_without_negative_age():
    assert _age_seconds(None, 2_000) is None
    assert _age_seconds(2_100, 2_000) == 0.0
