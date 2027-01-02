from datetime import datetime, timezone
from email.utils import format_datetime
import json
from types import SimpleNamespace

import pytest
from PIL import Image
from io import BytesIO

from execution.macro_news_art import generate_macro_news_art
from execution.news_macro_hub import (
    CACHE_VERSION,
    RSS_SOURCES,
    TRANSLATION_CACHE_FILE,
    _classify,
    _fetch_rss,
    _google_news_source,
    _parallel_collect,
    build_macro_news_hub,
    generate_daily_macro_briefing,
    macro_hub_items_for_live_feed,
    translate_macro_news_items,
)


def test_google_news_source_reads_structured_publisher():
    assert _google_news_source({"source": {"title": "Agência Brasil"}}) == "Agência Brasil"


def test_economist_rss_is_collected_as_credited_headline(monkeypatch):
    feed_url = "https://www.economist.com/finance-and-economics/rss.xml"
    rss = b"""<?xml version='1.0' encoding='UTF-8'?>
    <rss version='2.0'><channel><item>
      <title>Bond yields are rising everywhere except China</title>
      <description>The central bank changed its policy rate.</description>
      <link>https://www.economist.com/finance-and-economics/example</link>
      <pubDate>Thu, 19 Nov 2026 10:04:37 +0000</pubDate>
    </item></channel></rss>"""

    def fake_get(url, **_kwargs):
        if url != feed_url:
            raise RuntimeError("not mocked")
        return SimpleNamespace(
            content=rss,
            headers={"content-type": "text/xml"},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr("execution.news_macro_hub.requests.get", fake_get)
    rows = _fetch_rss(limit_per_source=1)

    economist_rows = [row for row in rows if row["source"] == "The Economist"]
    assert RSS_SOURCES["The Economist"][1] == feed_url
    assert len(economist_rows) == 1
    assert economist_rows[0]["title"] == "Bond yields are rising everywhere except China"
    assert economist_rows[0]["link"].startswith("https://www.economist.com/")
    assert economist_rows[0]["provider"] == "RSS"


def test_oilprice_rss_is_collected_and_classified_as_energy_news(monkeypatch):
    feed_url = "https://oilprice.com/rss/main"
    published = format_datetime(datetime.now(timezone.utc))
    rss = f"""<?xml version='1.0' encoding='UTF-8'?>
    <rss version='2.0'><channel><item>
      <title>Oil supply disruption pushes Brent crude higher</title>
      <description>Oil markets react to a disruption in crude supply.</description>
      <link>https://oilprice.com/example/oil-supply.html</link>
      <pubDate>{published}</pubDate>
    </item></channel></rss>""".encode("utf-8")

    def fake_get(url, **_kwargs):
        if url != feed_url:
            raise RuntimeError("not mocked")
        return SimpleNamespace(
            content=rss,
            headers={"content-type": "text/xml"},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr("execution.news_macro_hub.requests.get", fake_get)
    rows = _fetch_rss(limit_per_source=1)

    oilprice_rows = [row for row in rows if row["source"] == "OilPrice"]
    assert RSS_SOURCES["OilPrice"] == ("nivel_2", feed_url)
    assert len(oilprice_rows) == 1
    classified = _classify(oilprice_rows[0])
    assert classified is not None
    assert "Petróleo/Energia" in classified["themes"]
    assert "Petróleo" in classified["assets"]


@pytest.mark.parametrize(("source", "feed_url", "title", "theme"), [
    ("BLS - CPI", "https://www.bls.gov/feed/cpi.rss", "Inflation cools as consumer prices ease", "Inflação"),
    ("BLS - Emprego", "https://www.bls.gov/feed/empsit.rss", "Payroll employment and unemployment update", "Atividade"),
    ("BLS - JOLTS", "https://www.bls.gov/feed/jolts.rss", "Job openings and hires change little", "Atividade"),
    ("BEA", "https://apps.bea.gov/rss/rss.xml", "Gross domestic product growth revised higher", "Atividade"),
])
def test_official_us_economic_feeds_are_collected_and_classified(monkeypatch, source, feed_url, title, theme):
    published = format_datetime(datetime.now(timezone.utc))
    rss = f"""<?xml version='1.0' encoding='UTF-8'?>
    <rss version='2.0'><channel><item>
      <title>{title}</title>
      <description>Official economic release for the latest reporting period.</description>
      <link>{feed_url}/example-release</link>
      <pubDate>{published}</pubDate>
    </item></channel></rss>""".encode("utf-8")

    def fake_get(url, **_kwargs):
        if url != feed_url:
            raise RuntimeError("not mocked")
        return SimpleNamespace(
            content=rss,
            headers={"content-type": "text/xml"},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr("execution.news_macro_hub.requests.get", fake_get)
    rows = _fetch_rss(limit_per_source=1)
    source_rows = [row for row in rows if row["source"] == source]

    assert RSS_SOURCES[source] == ("nivel_1", feed_url)
    assert len(source_rows) == 1
    classified = _classify(source_rows[0])
    assert classified is not None
    assert theme in classified["themes"]


def test_macro_hub_refreshes_cache_created_before_oilprice_was_added(monkeypatch, tmp_path):
    cache_file = tmp_path / "news_macro_hub.json"
    old_snapshot = {
        "cache_version": CACHE_VERSION - 1,
        "updated_ts": datetime.now(timezone.utc).timestamp(),
        "items": [{"id": "old", "title": "Previous snapshot"}],
    }
    cache_file.write_text(json.dumps(old_snapshot), encoding="utf-8")

    monkeypatch.setattr("execution.news_macro_hub.CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("execution.news_macro_hub.CACHE_FILE", str(cache_file))
    monkeypatch.setattr("execution.news_macro_hub._fetch_rss", lambda: [{
        "id": "oilprice-1",
        "source": "OilPrice",
        "level": "nivel_2",
        "provider": "RSS",
        "title": "Oil supply disruption pushes Brent crude higher",
        "summary": "Oil markets react to a disruption in crude supply.",
        "link": "https://oilprice.com/example/oil-supply.html",
        "timestamp": datetime.now(timezone.utc).timestamp(),
    }])
    monkeypatch.setattr("execution.news_macro_hub._fetch_google_news", lambda: [])
    monkeypatch.setattr("execution.news_macro_hub._fetch_gdelt", lambda: [])

    result = build_macro_news_hub()

    assert result["cache_version"] == CACHE_VERSION
    assert result["items"][0]["source"] == "OilPrice"
    assert result["items"][0]["id"] == "oilprice-1"


def test_macro_hub_items_adapt_to_shared_sidebar_feed_schema():
    rows = macro_hub_items_for_live_feed({"items": [{
        "id": "macro-1",
        "title": " Fed holds rates ",
        "summary": "Policy remains restrictive.",
        "source": "Federal Reserve",
        "provider": "RSS",
        "timestamp": 1_800_000_000,
    }]})

    assert len(rows) == 1
    assert rows[0]["title_en"] == "Fed holds rates"
    assert rows[0]["description"] == "Policy remains restrictive."
    assert rows[0]["sources"] == ["Federal Reserve"]
    assert rows[0]["feed_group"] == "Mural Macro"


def test_macro_news_art_is_a_deterministic_theme_based_png():
    first = generate_macro_news_art("Juros & Fed", "story-1")
    same = generate_macro_news_art("Juros & Fed", "story-1")
    other_theme = generate_macro_news_art("Brasil", "story-1")

    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert first == same
    assert first != other_theme
    with Image.open(BytesIO(first)) as image:
        assert image.size == (640, 280)


def test_parallel_collection_preserves_task_order():
    def slow_first():
        import time
        time.sleep(0.03)
        return [{"title": "first"}]

    def fast_second():
        return [{"title": "second"}]

    rows = _parallel_collect([slow_first, fast_second], max_workers=2)

    assert [row["title"] for row in rows] == ["first", "second"]


def test_macro_news_translation_is_cached_and_keeps_original(monkeypatch, tmp_path):
    monkeypatch.setattr("execution.news_macro_hub.TRANSLATION_CACHE_FILE", str(tmp_path / "translations.json"))
    calls = []

    class TranslationResponse:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

        def json(self):
            return [[[f"PT: {self.text}", self.text, None, None]], None, "en"]

    def fake_get(_url, params, **_kwargs):
        calls.append(params["q"])
        return TranslationResponse(params["q"])

    monkeypatch.setattr("execution.news_macro_hub.requests.get", fake_get)
    original = {"title": "Fed holds rates", "summary": "Policy remains restrictive.", "id": "story-1"}

    first = translate_macro_news_items([original])[0]
    second = translate_macro_news_items([original])[0]

    assert first["title_pt"] == "PT: Fed holds rates"
    assert first["summary_pt"] == "PT: Policy remains restrictive."
    assert first["translation_ok"] is True
    assert original["title"] == "Fed holds rates"
    assert second["title_pt"] == first["title_pt"]
    assert calls == ["Fed holds rates", "Policy remains restrictive."]
    assert TRANSLATION_CACHE_FILE.endswith("macro_news_translation_cache.json")


def test_classification_marks_brazil_politics_and_recent_breaking_news():
    item = _classify({
        "id": "news-breaking",
        "title": "Última hora: Congresso aprova medida fiscal no Brasil",
        "summary": "",
        "source": "Agência Brasil",
        "level": "nivel_2",
        "timestamp": datetime.now(timezone.utc).timestamp(),
    })

    assert item["breaking"] is True
    assert "Política" in item["themes"]
    assert "Brasil" in item["themes"]
    assert {"Brasil", "Política", "Breaking news"}.issubset(item["sections"])


def test_daily_briefing_runs_locally_without_api_and_uses_feed_evidence():
    items = [{
        "id": "news-1",
        "title": "Fed mantém juros",
        "summary": "O Federal Reserve manteve a taxa de juros nesta reunião. O comunicado afirmou que novas decisões dependerão dos dados de inflação e emprego.",
        "source": "Federal Reserve",
        "link": "https://example.com/news-1",
        "themes": ["Fed/Juros EUA"],
        "assets": ["US10Y/US30Y"],
        "sections": ["Macro global"],
    }]
    result = generate_daily_macro_briefing(items)

    assert len(result["stories"]) == 1
    assert result["stories"][0]["source_ids"] == ["news-1"]
    assert result["stories"][0]["primary_confirmation"] is True
    assert result["stories"][0]["confidence"] == "Alta"
    assert result["stories"][0]["summary"].startswith("O Federal Reserve manteve")
    assert "trajetoria de juros" in result["stories"][0]["interpretation"]
    assert result["model"] == "Local deterministico"
