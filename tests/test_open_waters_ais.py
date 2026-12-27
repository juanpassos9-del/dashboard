import io
import json
import zipfile

import pandas as pd
import pydeck as pdk

from execution.open_waters_ais import (
    OPEN_WATERS_AREA_SQ_DEGREES,
    OpenWatersAISCollector,
    build_open_waters_3d_payload,
    build_open_waters_odbl_export,
    normalize_open_waters_snapshot,
    open_waters_source_policy,
    summarize_corridor_activity,
    tanker_tracks_from_points,
)


def test_anonymous_subscription_stays_inside_open_waters_area_limit():
    assert OPEN_WATERS_AREA_SQ_DEGREES == 84
    assert OPEN_WATERS_AREA_SQ_DEGREES <= 100


def test_snapshot_normalizer_filters_to_valid_tanker_positions():
    payload = {"features": [
        {"id": 1, "geometry": {"coordinates": [50.0, 25.0]}, "properties": {
            "mmsi": 123, "seen": "2026-12-26T14:00:00Z", "type": 80,
            "name": "TANKER", "sog": 10.0, "cog": 90, "source": "udp:test-station",
        }},
        {"id": 2, "geometry": {"coordinates": [51.0, 25.0]}, "properties": {
            "mmsi": 456, "seen": "2026-12-26T14:00:00Z", "type": 70, "name": "CARGO",
        }},
        {"id": 3, "geometry": {"coordinates": [181.0, 25.0]}, "properties": {
            "mmsi": 789, "seen": "2026-12-26T14:00:00Z", "type": 81,
        }},
    ]}

    points = normalize_open_waters_snapshot(payload)

    assert points["mmsi"].tolist() == ["123"]
    assert points.iloc[0]["vessel_name"] == "TANKER"
    assert points.iloc[0]["source"] == "udp:test-station"
    assert points.iloc[0]["timestamp"].isoformat() == "2026-12-26T14:00:00+00:00"


def test_corridor_summary_counts_only_recent_observed_positions_in_selected_region():
    now = pd.Timestamp("2026-12-26T18:00:00Z")
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": now - pd.Timedelta(minutes=3), "latitude": 26.0, "longitude": 55.0, "source": "udp:a"},
        {"mmsi": "1", "timestamp": now - pd.Timedelta(minutes=2), "latitude": 26.1, "longitude": 55.1, "source": "udp:a"},
        {"mmsi": "2", "timestamp": now - pd.Timedelta(minutes=1), "latitude": 26.2, "longitude": 55.2, "source": "aishub"},
        {"mmsi": "3", "timestamp": now - pd.Timedelta(hours=1), "latitude": 26.0, "longitude": 55.0, "source": "udp:b"},
        {"mmsi": "4", "timestamp": now - pd.Timedelta(minutes=1), "latitude": 10.0, "longitude": 55.0, "source": "udp:c"},
    ])

    summary = summarize_corridor_activity(points, {"state": "connected"}, "Estreito de Ormuz", now=now)

    assert summary["recent_tanker_count"] == 2
    assert summary["recent_position_count"] == 3
    assert summary["source_count"] == 2
    assert summary["observed"] is True
    assert summary["latest_position_at"] == "2026-12-26T17:59:00+00:00"
    assert "throughput" not in summary


def test_stream_collector_uses_static_type_then_records_tanker_positions_only():
    collector = OpenWatersAISCollector()
    event_time = pd.Timestamp.now(tz="UTC").isoformat()
    static_event = {
        "type": "event", "mmsi": 123456789, "msg_type": "ShipStaticData",
        "source": "udp:receiver-a",
        "message": {"UserID": 123456789, "Type": 80, "Name": "OIL SHIP", "ImoNumber": 7654321},
    }
    position_event = {
        "type": "event", "mmsi": 123456789, "msg_type": "PositionReport",
        "time": event_time, "lat": 25.1, "lon": 55.2, "source": "udp:receiver-a",
        "message": {"UserID": 123456789, "Sog": 12.4, "Cog": 91.0},
    }
    cargo_event = {
        "type": "event", "mmsi": 987654321, "msg_type": "ShipStaticData",
        "source": "udp:receiver-a",
        "message": {"UserID": 987654321, "Type": 70, "Name": "CARGO SHIP"},
    }

    assert collector.ingest_event({**static_event, "source": None}) is False
    assert collector.ingest_event(static_event) is False
    assert collector.ingest_event(position_event) is True
    assert collector.ingest_event(cargo_event) is False
    points, status = collector.snapshot()

    assert len(points) == 1
    assert points.iloc[0]["vessel_name"] == "OIL SHIP"
    assert points.iloc[0]["imo"] == "7654321"
    assert points.iloc[0]["sog"] == 12.4
    assert points.iloc[0]["source"] == "udp:receiver-a"
    assert status["last_event_at"] == event_time


def test_tracks_are_built_from_observed_stream_positions():
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:00:00Z"), "latitude": 25.0, "longitude": 55.0, "vessel_name": "TANKER", "vessel_type": "80", "sog": 12, "cog": 90, "imo": "", "source": "a"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 25.0, "longitude": 55.005, "vessel_name": "TANKER", "vessel_type": "80", "sog": 12, "cog": 90, "imo": "", "source": "a"},
    ])

    tracks = tanker_tracks_from_points(points)

    assert len(tracks) == 1
    assert tracks[0]["name"] == "TANKER"
    assert len(tracks[0]["segments"][0]) == 2


def test_3d_payload_uses_observed_tracks_and_heading_aligned_hulls():
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:00:00Z"), "latitude": 25.0, "longitude": 55.0, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 25.0, "longitude": 55.005, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "2", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 26.0, "longitude": 56.0, "vessel_name": "NO COURSE", "sog": None, "cog": None, "source": "aishub"},
    ])

    payload = build_open_waters_3d_payload(points)

    assert len(payload["routes"]) == 1
    assert payload["routes"][0]["point_count"] == 2
    assert len(payload["vessels"]) == 2
    assert len(payload["vessels"][0]["polygon"]) == 7
    assert payload["vessels"][0]["heading_marker"] == "^"
    assert payload["vessels"][0]["heading_angle"] == 90.0
    assert "polygon" not in payload["vessels"][1]


def test_3d_payload_splits_route_after_observation_gap():
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:00:00Z"), "latitude": 25.0, "longitude": 55.0, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 25.0, "longitude": 55.001, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:50:00Z"), "latitude": 25.0, "longitude": 55.005, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:51:00Z"), "latitude": 25.0, "longitude": 55.006, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
    ])

    payload = build_open_waters_3d_payload(points)

    assert len(payload["routes"]) == 2
    assert [route["point_count"] for route in payload["routes"]] == [2, 2]


def test_3d_payload_serializes_as_interactive_pydeck_map():
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:00:00Z"), "latitude": 25.0, "longitude": 55.0, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 25.0, "longitude": 55.005, "vessel_name": "TANKER", "sog": 12, "cog": 90, "source": "udp:station"},
    ])
    payload = build_open_waters_3d_payload(points)
    deck = pdk.Deck(
        layers=[
            pdk.Layer("PathLayer", payload["routes"], get_path="path", get_color="color", get_width=5),
            pdk.Layer("PolygonLayer", payload["vessels"], get_polygon="polygon", get_fill_color="color", extruded=True, get_elevation=90),
            pdk.Layer("TextLayer", payload["vessels"], get_position="position", get_text="heading_marker", get_angle="heading_angle", get_size=22, size_units="pixels", get_color=[245, 250, 255, 255]),
        ],
        initial_view_state=pdk.ViewState(latitude=25, longitude=55, zoom=7, pitch=56, bearing=-24),
        map_provider="maplibre",
        map_style="https://tiles.openfreemap.org/styles/dark",
    )

    rendered = json.loads(deck.to_json())

    assert rendered["mapProvider"] == "maplibre"
    assert len(rendered["layers"]) == 3
    assert rendered["initialViewState"]["pitch"] == 56


def test_source_policy_excludes_sources_without_published_reuse_terms():
    assert open_waters_source_policy("udp:abc") == "volunteer_odbl"
    assert open_waters_source_policy("station:abc") == "volunteer_odbl"
    assert open_waters_source_policy("aishub") == "aishub"
    assert open_waters_source_policy("barentswatch") == "barentswatch"
    assert open_waters_source_policy("aisstream") is None
    assert open_waters_source_policy("unknown-feed") is None


def test_odbl_export_contains_only_volunteer_records_and_license_notice():
    points = pd.DataFrame([
        {"mmsi": "1", "timestamp": pd.Timestamp("2026-12-26T14:00:00Z"), "latitude": 25.0, "longitude": 55.0, "source": "udp:abc"},
        {"mmsi": "2", "timestamp": pd.Timestamp("2026-12-26T14:01:00Z"), "latitude": 25.1, "longitude": 55.1, "source": "aishub"},
    ])

    content = build_open_waters_odbl_export(points)

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        csv_text = archive.read("open_waters_volunteer_positions.csv").decode("utf-8")
        notice = archive.read("README.txt").decode("utf-8")
    assert "udp:abc" in csv_text
    assert "aishub" not in csv_text
    assert "Open Database License (ODbL) 1.0" in notice
