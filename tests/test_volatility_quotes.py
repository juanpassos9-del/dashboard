from datetime import datetime, timezone

from execution.fetch_global_markets import _fetch_deribit_dvol_candidate


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_deribit_dvol_candidate_uses_recent_btc_index_candles(monkeypatch):
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    calls = []

    def fake_get(url, *, params, timeout):
        calls.append((url, params, timeout))
        return _Response({
            "result": {
                "data": [
                    [now_ms - 60_000, 50.0, 51.0, 49.0, 50.0],
                    [now_ms, 50.0, 53.0, 49.5, 52.0],
                ]
            }
        })

    monkeypatch.setattr("execution.fetch_global_markets.requests.get", fake_get)

    quote = _fetch_deribit_dvol_candidate("DVOL BTC", "DERIBIT:BTC-DVOL")

    assert quote["price"] == 52.0
    assert quote["change"] == 4.0
    assert quote["source"] == "Deribit API"
    assert quote["source_symbol"] == "BTC DVOL"
    assert quote["age_seconds"] < 5
    assert calls[0][1]["currency"] == "BTC"
    assert calls[0][1]["resolution"] == "60"


def test_deribit_dvol_candidate_ignores_other_symbols():
    assert _fetch_deribit_dvol_candidate("VIX", "^VIX") is None
