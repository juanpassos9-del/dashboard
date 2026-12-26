"""Normalize NOAA AccessAIS exports and build bounded tanker tracks."""

from __future__ import annotations

import math
import re
import io
import zipfile
from typing import Any

import pandas as pd


MAX_UPLOAD_BYTES = 80 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 160 * 1024 * 1024
MAX_UPLOAD_ROWS = 500_000


def _column_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower()) if value is not None else ""


def load_noaa_accessais_file(raw_bytes: bytes, filename: str) -> pd.DataFrame:
    """Read a bounded NOAA CSV/ZIP upload without extracting files to disk."""
    if not isinstance(raw_bytes, bytes) or not raw_bytes:
        raise ValueError("O arquivo enviado está vazio.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("O arquivo excede o limite de 80 MB. Exporte uma região/período menor no AccessAIS.")

    suffix = str(filename or "").lower().rsplit(".", 1)[-1]
    source: Any = io.BytesIO(raw_bytes)
    if suffix == "zip":
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
        except zipfile.BadZipFile as exc:
            raise ValueError("O ZIP não pôde ser aberto.") from exc
        csv_members = [item for item in archive.infolist() if not item.is_dir() and item.filename.lower().endswith(".csv")]
        if len(csv_members) != 1:
            archive.close()
            raise ValueError("O ZIP precisa conter exatamente um arquivo CSV.")
        member = csv_members[0]
        if member.file_size > MAX_UNCOMPRESSED_BYTES:
            archive.close()
            raise ValueError("O CSV dentro do ZIP excede o limite de leitura de 160 MB.")
        source = archive.open(member, "r")
    elif suffix != "csv":
        raise ValueError("Formato não suportado. Envie um CSV ou ZIP exportado pelo NOAA AccessAIS.")

    try:
        frame = pd.read_csv(source, nrows=MAX_UPLOAD_ROWS + 1, low_memory=False, encoding="utf-8-sig")
    except pd.errors.EmptyDataError as exc:
        source.close()
        if suffix == "zip":
            archive.close()
        raise ValueError("O CSV está vazio ou não tem cabeçalho.") from exc
    except UnicodeDecodeError:
        if suffix == "zip":
            source.close()
            archive.close()
            archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
            member = next(item for item in archive.infolist() if not item.is_dir() and item.filename.lower().endswith(".csv"))
            source = archive.open(member, "r")
        else:
            source = io.BytesIO(raw_bytes)
        try:
            frame = pd.read_csv(source, nrows=MAX_UPLOAD_ROWS + 1, low_memory=False, encoding="latin-1")
        finally:
            source.close()
            if suffix == "zip":
                archive.close()
    else:
        source.close()
        if suffix == "zip":
            archive.close()
    if len(frame) > MAX_UPLOAD_ROWS:
        raise ValueError("O CSV tem mais de 500 mil linhas. Reduza a região ou o intervalo no AccessAIS e exporte novamente.")
    return normalize_noaa_tanker_points(frame)


def normalize_noaa_tanker_points(frame: pd.DataFrame) -> pd.DataFrame:
    """Return validated tanker-only NOAA points with canonical column names."""
    if not isinstance(frame, pd.DataFrame) or (frame.empty and len(frame.columns) == 0):
        return pd.DataFrame(columns=["mmsi", "timestamp", "latitude", "longitude", "vessel_name", "vessel_type", "sog", "cog", "imo"])

    aliases = {
        "mmsi": {"mmsi", "maritimemobileserviceidentity"},
        "timestamp": {"basedatetime", "basedatetimeutc", "timestamp", "time", "txdttm", "sequencedttm"},
        "latitude": {"lat", "latitude"},
        "longitude": {"lon", "lng", "longitude"},
        "vessel_name": {"vesselname", "name", "shipname"},
        "vessel_type": {"type", "vesseltype", "shiptype", "shipandcargotype", "vesseltypename"},
        "sog": {"sog", "speedoverground", "speed"},
        "cog": {"cog", "courseoverground", "course"},
        "imo": {"imo", "imonumber"},
    }
    columns_by_key = {_column_key(column): column for column in frame.columns}
    selected: dict[str, str] = {}
    for canonical, names in aliases.items():
        source = next((columns_by_key[name] for name in names if name in columns_by_key), None)
        if source is not None:
            selected[canonical] = source

    missing = [key for key in ("mmsi", "timestamp", "latitude", "longitude", "vessel_type") if key not in selected]
    if missing:
        raise ValueError("CSV NOAA sem campos obrigatórios: " + ", ".join(missing))

    points = pd.DataFrame({canonical: frame[source] for canonical, source in selected.items()})
    points["mmsi"] = points["mmsi"].astype("string").str.replace(r"\.0$", "", regex=True).str.strip()
    points["timestamp"] = pd.to_datetime(points["timestamp"], utc=True, errors="coerce")
    for key in ("latitude", "longitude", "sog", "cog"):
        if key in points:
            points[key] = pd.to_numeric(points[key], errors="coerce")
    points["vessel_type"] = points["vessel_type"].astype("string").str.strip()
    type_number = pd.to_numeric(points["vessel_type"], errors="coerce")
    tanker_code = type_number.between(80, 89, inclusive="both")
    tanker_name = points["vessel_type"].str.contains("tanker", case=False, na=False)
    points = points[tanker_code | tanker_name].copy()
    points = points.dropna(subset=["mmsi", "timestamp", "latitude", "longitude"])
    points = points[
        points["latitude"].between(-90, 90)
        & points["longitude"].between(-180, 180)
    ].copy()
    for key in ("vessel_name", "imo"):
        if key not in points:
            points[key] = ""
        points[key] = points[key].fillna("").astype(str).str.strip()
    for key in ("sog", "cog"):
        if key not in points:
            points[key] = pd.NA
    points = points.drop_duplicates(["mmsi", "timestamp"]).sort_values(["mmsi", "timestamp"])
    return points[["mmsi", "timestamp", "latitude", "longitude", "vessel_name", "vessel_type", "sog", "cog", "imo"]].reset_index(drop=True)


def _distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_nm = 3440.065
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    value = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(value)))


def tanker_track_segments(points: pd.DataFrame, selected_mmsi: list[str] | None = None) -> list[dict[str, Any]]:
    """Split tracks at long outages or implausibly large point gaps."""
    if points.empty:
        return []
    selected = {str(value) for value in selected_mmsi} if selected_mmsi else None
    tracks = []
    for mmsi, vessel in points.groupby("mmsi", sort=False):
        if selected is not None and str(mmsi) not in selected:
            continue
        vessel = vessel.sort_values("timestamp")
        segments: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        previous = None
        for row in vessel.itertuples(index=False):
            point = {
                "timestamp": row.timestamp,
                "latitude": float(row.latitude),
                "longitude": float(row.longitude),
                "sog": None if pd.isna(row.sog) else float(row.sog),
                "cog": None if pd.isna(row.cog) else float(row.cog),
            }
            split = False
            if previous is not None:
                minutes = (point["timestamp"] - previous["timestamp"]).total_seconds() / 60
                distance = _distance_nm(previous["latitude"], previous["longitude"], point["latitude"], point["longitude"])
                split = minutes > 30 or distance > 1.0
            if split and current:
                segments.append(current)
                current = []
            current.append(point)
            previous = point
        if current:
            segments.append(current)
        name = next((str(value).strip() for value in vessel["vessel_name"] if str(value).strip()), "")
        imo = next((str(value).strip() for value in vessel["imo"] if str(value).strip()), "")
        tracks.append({
            "mmsi": str(mmsi),
            "name": name or f"MMSI {mmsi}",
            "imo": imo,
            "point_count": int(len(vessel)),
            "first_seen": vessel["timestamp"].min(),
            "last_seen": vessel["timestamp"].max(),
            "segments": [segment for segment in segments if len(segment) >= 2],
        })
    tracks.sort(key=lambda item: item["point_count"], reverse=True)
    return tracks

