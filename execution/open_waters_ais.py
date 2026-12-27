"""Shared, page-scoped anonymous Open Waters AIS collector for tanker routes."""

from __future__ import annotations

import json
import io
import math
import random
import threading
import time
import zipfile
from typing import Any

import pandas as pd
import requests

from execution.oil_ais import tanker_track_segments


APP_USER_AGENT = "TTS Market Dashboard/1.0 (https://github.com/juanpassos9-del/dashboard)"
OPEN_WATERS_REGIONS = {
    "Estreito de Ormuz": (24.0, 51.0, 28.0, 57.0),
    "Canal de Suez": (29.0, 32.0, 31.0, 35.0),
    "Malaca · Singapura": (0.0, 98.0, 5.0, 104.0),
    "Golfo do México": (20.0, -96.0, 24.0, -90.0),
}
OPEN_WATERS_BBOXES = tuple(OPEN_WATERS_REGIONS.values())
OPEN_WATERS_AREA_SQ_DEGREES = sum(
    (north - south) * (east - west)
    for south, west, north, east in OPEN_WATERS_BBOXES
)
POSITION_MESSAGE_TYPES = {
    "PositionReport",
    "StandardClassBPositionReport",
    "ExtendedClassBPositionReport",
    "LongRangeAisBroadcastMessage",
}
MAX_TRACK_POINTS = 50_000
MAX_VESSEL_METADATA = 20_000
TRACK_RETENTION = pd.Timedelta(hours=6)
IDLE_STOP_SECONDS = 20
OPEN_WATERS_SOURCE_CREDITS = {
    "volunteer_odbl": "Open Waters AIS volunteer database (ODbL 1.0)",
    "aishub": "AISHub contributors",
    "barentswatch": "BarentsWatch / Norwegian Coastal Administration",
    "digitraffic": "Fintraffic Digitraffic",
    "kystverket": "Norwegian Coastal Administration (Kystverket)",
}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
        return result if pd.notna(result) else None
    except (TypeError, ValueError):
        return None


def open_waters_source_policy(source: Any) -> str | None:
    source_key = str(source or "").strip().lower()
    if source_key.startswith(("udp:", "station:")):
        return "volunteer_odbl"
    if source_key in {"aishub", "barentswatch", "digitraffic", "kystverket"}:
        return source_key
    return None


def build_open_waters_odbl_export(points: pd.DataFrame) -> bytes:
    """Package only volunteer-derived positions with the ODbL attribution notice."""
    if points.empty or "source" not in points:
        raise ValueError("Não há posições voluntárias disponíveis para exportar.")
    volunteer = points[points["source"].map(open_waters_source_policy) == "volunteer_odbl"].copy()
    if volunteer.empty:
        raise ValueError("Não há posições voluntárias disponíveis para exportar.")
    if "timestamp" in volunteer:
        volunteer["timestamp"] = pd.to_datetime(volunteer["timestamp"], utc=True, errors="coerce").map(
            lambda value: value.isoformat() if pd.notna(value) else ""
        )
    output = io.BytesIO()
    notice = (
        "Contains information from the Open Waters AIS volunteer database, available under the Open Database License (ODbL) 1.0.\n"
        "Source: https://openwaters.io/ais/\n"
        "License: https://opendatacommons.org/licenses/odbl/1-0/\n"
        "This CSV is a derived, six-hour rolling sample collected by the TTS dashboard. The source field is preserved.\n"
        "Positions can be delayed or incomplete. Not for navigation or safety decisions.\n"
    )
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("open_waters_volunteer_positions.csv", volunteer.to_csv(index=False).encode("utf-8"))
        archive.writestr("README.txt", notice.encode("utf-8"))
    return output.getvalue()


def normalize_open_waters_snapshot(payload: dict[str, Any]) -> pd.DataFrame:
    """Convert the public GeoJSON vessel snapshot into tanker-only AIS fixes."""
    rows = []
    for feature in payload.get("features", []) if isinstance(payload, dict) else []:
        if not isinstance(feature, dict):
            continue
        properties = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []
        vessel_type = _number(properties.get("type"))
        source = properties.get("source") or ""
        if vessel_type is None or not 80 <= vessel_type <= 89 or len(coordinates) < 2:
            continue
        if open_waters_source_policy(source) is None:
            continue
        rows.append({
            "mmsi": str(properties.get("mmsi") or feature.get("id") or "").strip(),
            "timestamp": properties.get("seen"),
            "latitude": coordinates[1],
            "longitude": coordinates[0],
            "vessel_name": str(properties.get("name") or "").strip(),
            "vessel_type": str(int(vessel_type)),
            "sog": properties.get("sog"),
            "cog": properties.get("cog"),
            "imo": str(properties.get("imo") or "").strip(),
            "source": source,
        })
    if not rows:
        return pd.DataFrame(columns=["mmsi", "timestamp", "latitude", "longitude", "vessel_name", "vessel_type", "sog", "cog", "imo", "source"])
    points = pd.DataFrame(rows)
    points["timestamp"] = pd.to_datetime(points["timestamp"], utc=True, errors="coerce")
    for field in ("latitude", "longitude", "sog", "cog"):
        points[field] = pd.to_numeric(points[field], errors="coerce")
    points = points.dropna(subset=["mmsi", "timestamp", "latitude", "longitude"])
    points = points[points["latitude"].between(-90, 90) & points["longitude"].between(-180, 180)]
    return points.drop_duplicates(["mmsi", "timestamp"]).sort_values(["mmsi", "timestamp"]).reset_index(drop=True)


def _message_ship_type(message: dict[str, Any]) -> int | None:
    for field in ("Type", "ShipType", "VesselType", "ShipAndCargoType", "TypeOfShipAndCargoType"):
        value = _number(message.get(field))
        if value is not None:
            return int(value)
    for part_name in ("ReportB", "PartB", "StaticDataReportB"):
        part = message.get(part_name)
        if isinstance(part, dict):
            for field in ("ShipType", "Type", "VesselType"):
                value = _number(part.get(field))
                if value is not None:
                    return int(value)
    return None


def _message_name(message: dict[str, Any]) -> str:
    for field in ("Name", "ShipName", "VesselName"):
        value = message.get(field)
        if value:
            return str(value).strip()
    report = message.get("ReportA") or message.get("PartA")
    if isinstance(report, dict) and report.get("Name"):
        return str(report["Name"]).strip()
    return ""


class OpenWatersAISCollector:
    """One process-wide stream shared by users and stopped after the page goes idle."""

    def __init__(self):
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._last_active = 0.0
        self._points: dict[tuple[str, str], dict[str, Any]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}
        self._last_prune_at = 0.0
        self._status: dict[str, Any] = {
            "state": "idle", "connected_at": None, "last_event_at": None,
            "last_error": None, "source": "Open Waters AIS",
        }

    def activate(self) -> None:
        with self._lock:
            self._last_active = time.monotonic()
            if self._thread is None or not self._thread.is_alive():
                self._status.update({"state": "connecting", "last_error": None})
                self._thread = threading.Thread(target=self._run, name="open-waters-ais", daemon=True)
                self._thread.start()

    def snapshot(self) -> tuple[pd.DataFrame, dict[str, Any]]:
        with self._lock:
            points = pd.DataFrame(list(self._points.values()))
            status = dict(self._status)
        if points.empty:
            points = pd.DataFrame(columns=["mmsi", "timestamp", "latitude", "longitude", "vessel_name", "vessel_type", "sog", "cog", "imo", "source"])
        else:
            points["timestamp"] = pd.to_datetime(points["timestamp"], utc=True, errors="coerce")
        return points, status

    def ingest_event(self, event: dict[str, Any]) -> bool:
        """Consume one native Open Waters event; return whether a tanker fix was added."""
        if not isinstance(event, dict) or event.get("type") != "event":
            return False
        source = event.get("source")
        if open_waters_source_policy(source) is None:
            return False
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        mmsi = str(event.get("mmsi") or message.get("UserID") or "").strip()
        if not mmsi:
            return False
        vessel_type = _message_ship_type(message)
        name = _message_name(message) or str(event.get("name") or "").strip()
        imo = str(message.get("ImoNumber") or message.get("IMO") or "").strip()
        with self._lock:
            meta = self._metadata.setdefault(mmsi, {"vessel_type": None, "vessel_name": "", "imo": "", "last_seen_monotonic": time.monotonic()})
            meta["last_seen_monotonic"] = time.monotonic()
            if vessel_type is not None:
                meta["vessel_type"] = vessel_type
            if name:
                meta["vessel_name"] = name
            if imo and imo not in {"0", "0000000"}:
                meta["imo"] = imo
            is_tanker = meta.get("vessel_type") is not None and 80 <= int(meta["vessel_type"]) <= 89

        msg_type = str(event.get("msg_type") or "")
        if not is_tanker or msg_type not in POSITION_MESSAGE_TYPES:
            return False
        latitude = _number(event.get("lat"))
        longitude = _number(event.get("lon"))
        timestamp = pd.to_datetime(event.get("time"), utc=True, errors="coerce")
        if latitude is None or longitude is None or pd.isna(timestamp):
            return False
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            return False
        row = {
            "mmsi": mmsi, "timestamp": timestamp,
            "latitude": latitude, "longitude": longitude,
            "vessel_name": meta.get("vessel_name") or f"MMSI {mmsi}",
            "vessel_type": str(meta["vessel_type"]),
            "sog": _number(message.get("Sog")),
            "cog": _number(message.get("Cog")),
            "imo": meta.get("imo", ""),
            "source": str(source),
        }
        key = (mmsi, timestamp.isoformat())
        now_utc = pd.Timestamp.now(tz="UTC")
        with self._lock:
            self._points[key] = row
            cutoff = now_utc - TRACK_RETENTION
            now_monotonic = time.monotonic()
            if len(self._points) > MAX_TRACK_POINTS or now_monotonic - self._last_prune_at >= 60:
                self._points = {
                    point_key: point for point_key, point in self._points.items()
                    if pd.Timestamp(point["timestamp"]) >= cutoff
                }
                if len(self._points) > MAX_TRACK_POINTS:
                    ordered = sorted(self._points.items(), key=lambda item: item[1]["timestamp"])
                    self._points = dict(ordered[-MAX_TRACK_POINTS:])
                if len(self._metadata) > MAX_VESSEL_METADATA:
                    self._metadata = dict(sorted(
                        self._metadata.items(), key=lambda item: item[1].get("last_seen_monotonic", 0)
                    )[-MAX_VESSEL_METADATA:])
                self._last_prune_at = now_monotonic
            self._status["last_event_at"] = timestamp.isoformat()
        return True

    def ingest_snapshot(self, payload: dict[str, Any]) -> int:
        points = normalize_open_waters_snapshot(payload)
        now_utc = pd.Timestamp.now(tz="UTC")
        cutoff = now_utc - TRACK_RETENTION
        points = points[points["timestamp"] >= cutoff]
        with self._lock:
            for row in points.to_dict(orient="records"):
                mmsi = str(row["mmsi"])
                meta = self._metadata.setdefault(mmsi, {"vessel_type": None, "vessel_name": "", "imo": "", "last_seen_monotonic": time.monotonic()})
                meta.update({"vessel_type": int(row["vessel_type"]), "vessel_name": row["vessel_name"], "imo": row["imo"], "last_seen_monotonic": time.monotonic()})
                key = (mmsi, row["timestamp"].isoformat())
                row["mmsi"] = mmsi
                self._points[key] = row
            if len(self._points) > MAX_TRACK_POINTS:
                ordered = sorted(self._points.items(), key=lambda item: item[1]["timestamp"])
                self._points = dict(ordered[-MAX_TRACK_POINTS:])
        return len(points)

    def _active(self) -> bool:
        with self._lock:
            return time.monotonic() - self._last_active <= IDLE_STOP_SECONDS

    def _set_status(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._status.update({"state": state, "last_error": error})
            if state == "connected":
                self._status["connected_at"] = pd.Timestamp.now(tz="UTC").isoformat()

    def _seed_snapshot(self) -> None:
        params = [("type", "80-89"), ("kind", "vessel"), ("max_age", "6h"), ("max_age_moving", "15m")]
        params.extend(("bbox", ",".join(str(value) for value in box)) for box in OPEN_WATERS_BBOXES)
        response = requests.get(
            "https://ais.openwaters.io/v1/vessels",
            params=params,
            headers={"User-Agent": APP_USER_AGENT},
            timeout=12,
        )
        response.raise_for_status()
        self.ingest_snapshot(response.json())

    def _run(self) -> None:
        backoff = 2.0
        last_seed_at = 0.0
        try:
            while self._active():
                connection = None
                try:
                    import websocket

                    if time.monotonic() - last_seed_at >= 65:
                        self._seed_snapshot()
                        last_seed_at = time.monotonic()
                    connection = websocket.create_connection(
                        "wss://ais.openwaters.io/v1/stream",
                        timeout=10,
                        header=[f"User-Agent: {APP_USER_AGENT}"],
                        enable_multithread=True,
                    )
                    connection.settimeout(5)
                    subscription = {
                        "type": "subscribe",
                        "bbox": [list(box) for box in OPEN_WATERS_BBOXES],
                        "snapshot": True,
                    }
                    connection.send(json.dumps(subscription))
                    self._set_status("connected")
                    backoff = 2.0
                    while self._active():
                        try:
                            raw = connection.recv()
                        except websocket.WebSocketTimeoutException:
                            continue
                        if not raw:
                            raise ConnectionError("Open Waters fechou o stream.")
                        payload = json.loads(raw)
                        if payload.get("type") == "error":
                            raise ConnectionError(str(payload.get("error") or "Erro no stream Open Waters."))
                        self.ingest_event(payload)
                except Exception as exc:
                    if self._active():
                        self._set_status("reconnecting", f"Falha temporária: {type(exc).__name__}")
                        pause_until = time.monotonic() + backoff + random.uniform(0, min(1.0, backoff / 2))
                        while self._active() and time.monotonic() < pause_until:
                            time.sleep(0.5)
                        backoff = min(30.0, backoff * 2)
                finally:
                    if connection is not None:
                        try:
                            connection.close()
                        except Exception:
                            pass
        finally:
            with self._lock:
                self._points.clear()
                self._metadata.clear()
                self._status.update({"state": "idle", "last_error": None})


_COLLECTOR: OpenWatersAISCollector | None = None
_COLLECTOR_LOCK = threading.Lock()


def get_open_waters_collector() -> OpenWatersAISCollector:
    global _COLLECTOR
    with _COLLECTOR_LOCK:
        if _COLLECTOR is None:
            _COLLECTOR = OpenWatersAISCollector()
        return _COLLECTOR


def tanker_tracks_from_points(points: pd.DataFrame, limit: int = 12) -> list[dict[str, Any]]:
    if points.empty:
        return []
    summary = points.groupby("mmsi", sort=False).size().sort_values(ascending=False)
    selected = [str(value) for value in summary.head(limit).index]
    return tanker_track_segments(points, selected)


def summarize_corridor_activity(
    points: pd.DataFrame,
    status: dict[str, Any] | None,
    region_name: str,
    now: pd.Timestamp | None = None,
    window_minutes: int = 15,
) -> dict[str, Any]:
    """Summarize observed AIS coverage without inferring cargo or throughput."""
    state = str((status or {}).get("state") or "unknown")
    result = {
        "region": region_name,
        "collector_state": state,
        "window_minutes": int(window_minutes),
        "recent_tanker_count": 0,
        "recent_position_count": 0,
        "source_count": 0,
        "latest_age_seconds": None,
        "latest_position_at": None,
        "observed": False,
    }
    bounds = OPEN_WATERS_REGIONS.get(region_name)
    if bounds is None or points is None or points.empty or "timestamp" not in points:
        return result

    now = now or pd.Timestamp.now(tz="UTC")
    now = pd.Timestamp(now)
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    south, west, north, east = bounds
    corridor = points.copy()
    corridor["timestamp"] = pd.to_datetime(corridor["timestamp"], utc=True, errors="coerce")
    corridor = corridor[
        corridor["timestamp"].notna()
        & corridor["latitude"].between(south, north)
        & corridor["longitude"].between(west, east)
    ]
    if corridor.empty:
        return result

    latest = corridor["timestamp"].max()
    latest_age = max(0.0, (now - latest).total_seconds())
    recent = corridor[corridor["timestamp"] >= now - pd.Timedelta(minutes=max(1, int(window_minutes)))]
    result.update({
        "recent_tanker_count": int(recent["mmsi"].astype(str).nunique()) if "mmsi" in recent else 0,
        "recent_position_count": int(len(recent)),
        "source_count": int(recent["source"].nunique()) if "source" in recent else 0,
        "latest_age_seconds": round(latest_age),
        "latest_position_at": latest.isoformat(),
        "observed": bool(not recent.empty and latest_age <= max(900, int(window_minutes) * 60)),
    })
    return result


def _hull_polygon(longitude: float, latitude: float, course: float, length_m: float = 4200, beam_m: float = 1100) -> list[list[float]]:
    """Create an intentionally enlarged, heading-aligned hull footprint for the 3D map."""
    heading = math.radians(course % 360)
    sin_heading = math.sin(heading)
    cos_heading = math.cos(heading)
    half_length = length_m / 2
    half_beam = beam_m / 2
    profile = [
        (0, half_length),
        (half_beam * 0.7, half_length * 0.28),
        (half_beam, -half_length * 0.28),
        (half_beam * 0.82, -half_length),
        (-half_beam * 0.82, -half_length),
        (-half_beam, -half_length * 0.28),
        (-half_beam * 0.7, half_length * 0.28),
    ]
    longitude_scale = 111_320 * max(0.05, math.cos(math.radians(latitude)))
    polygon = []
    for across, along in profile:
        east = along * sin_heading + across * cos_heading
        north = along * cos_heading - across * sin_heading
        polygon.append([
            longitude + east / longitude_scale,
            latitude + north / 111_320,
        ])
    return polygon


def build_open_waters_3d_payload(points: pd.DataFrame, limit: int = 12) -> dict[str, list[dict[str, Any]]]:
    """Build observed route paths and latest 3D map markers from AIS records."""
    if points.empty:
        return {"routes": [], "vessels": []}

    required = {"mmsi", "timestamp", "latitude", "longitude"}
    if not required.issubset(points.columns):
        return {"routes": [], "vessels": []}

    track_points = points.copy()
    for column in ("vessel_name", "vessel_type", "sog", "cog", "imo"):
        if column not in track_points:
            track_points[column] = None

    palette = [
        [39, 215, 196, 220], [255, 159, 67, 220], [125, 211, 252, 220],
        [192, 132, 252, 220], [163, 230, 53, 220], [251, 113, 133, 220],
        [250, 204, 21, 220], [96, 165, 250, 220], [45, 212, 191, 220],
        [232, 121, 249, 220], [190, 242, 100, 220], [249, 115, 22, 220],
    ]
    routes: list[dict[str, Any]] = []
    vessels: list[dict[str, Any]] = []
    counts = track_points.groupby("mmsi", sort=False).size().sort_values(ascending=False)
    for index, mmsi in enumerate(counts.head(max(1, int(limit))).index):
        vessel_points = track_points[track_points["mmsi"] == mmsi].sort_values("timestamp")
        if vessel_points.empty:
            continue
        latest = vessel_points.iloc[-1]
        name = str(latest.get("vessel_name") or "Petroleiro").strip()
        source = str(latest.get("source") or "Fonte não informada")
        color = palette[index % len(palette)]
        for track in tanker_track_segments(vessel_points, [str(mmsi)]):
            for segment_index, segment in enumerate(track["segments"]):
                routes.append({
                    "path": [[point["longitude"], point["latitude"]] for point in segment],
                    "name": name,
                    "mmsi": str(mmsi),
                    "source": source,
                    "point_count": int(len(segment)),
                    "segment_index": segment_index,
                    "color": color,
                })

        longitude = float(latest["longitude"])
        latitude = float(latest["latitude"])
        course = _number(latest.get("cog"))
        vessel: dict[str, Any] = {
            "position": [longitude, latitude],
            "name": name,
            "mmsi": str(mmsi),
            "source": source,
            "timestamp": pd.Timestamp(latest["timestamp"]).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "sog": _number(latest.get("sog")),
            "cog": course,
            "color": color,
            "heading_marker": "^" if course is not None else ".",
            "heading_angle": float(course or 0.0),
        }
        if course is not None:
            vessel["polygon"] = _hull_polygon(longitude, latitude, course)
        vessels.append(vessel)
    return {"routes": routes, "vessels": vessels}
