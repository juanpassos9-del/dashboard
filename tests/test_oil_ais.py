import io
import zipfile

import pandas as pd
import pytest

from execution.oil_ais import (
    load_noaa_accessais_file,
    normalize_noaa_tanker_points,
    tanker_track_segments,
)


def _noaa_frame():
    return pd.DataFrame([
        {"MMSI": 111, "BaseDateTime": "2026-01-01T00:00:00", "LAT": 10, "LON": 20, "VesselType": 80, "VesselName": "TANKER A", "SOG": 12, "COG": 90, "IMO": "123"},
        {"MMSI": 111, "BaseDateTime": "2026-01-01T00:01:00", "LAT": 10, "LON": 20.005, "VesselType": 80, "VesselName": "TANKER A", "SOG": 12, "COG": 90, "IMO": "123"},
        {"MMSI": 111, "BaseDateTime": "2026-01-01T00:02:00", "LAT": 10, "LON": 20.5, "VesselType": 80, "VesselName": "TANKER A", "SOG": 12, "COG": 90, "IMO": "123"},
        {"MMSI": 111, "BaseDateTime": "2026-01-01T00:03:00", "LAT": 10, "LON": 20.505, "VesselType": 80, "VesselName": "TANKER A", "SOG": 12, "COG": 90, "IMO": "123"},
        {"MMSI": 222, "BaseDateTime": "2026-01-01T00:00:00", "LAT": 0, "LON": 0, "VesselType": 70, "VesselName": "CARGO", "SOG": 10, "COG": 20, "IMO": "456"},
        {"MMSI": 333, "BaseDateTime": "2026-01-01T00:00:00", "LAT": 91, "LON": 0, "VesselType": 81, "VesselName": "BAD COORD", "SOG": 10, "COG": 20, "IMO": "789"},
    ])


def test_normalize_keeps_only_valid_tanker_positions_and_canonical_fields():
    points = normalize_noaa_tanker_points(_noaa_frame())

    assert points["mmsi"].tolist() == ["111"] * 4
    assert points["latitude"].between(-90, 90).all()
    assert str(points["timestamp"].dtype) == "datetime64[ns, UTC]"
    assert points.iloc[0]["vessel_name"] == "TANKER A"


def test_tanker_tracks_split_when_observations_leave_a_large_gap():
    points = normalize_noaa_tanker_points(_noaa_frame())

    tracks = tanker_track_segments(points, ["111"])

    assert len(tracks) == 1
    assert len(tracks[0]["segments"]) == 2
    assert [len(segment) for segment in tracks[0]["segments"]] == [2, 2]
    assert tracks[0]["last_seen"].isoformat() == "2026-01-01T00:03:00+00:00"


def test_tanker_track_filter_does_not_return_unselected_vessels():
    points = normalize_noaa_tanker_points(_noaa_frame())

    assert tanker_track_segments(points, ["999"]) == []


def test_loader_accepts_noaa_csv_and_zip_without_extracting():
    csv_data = _noaa_frame().to_csv(index=False).encode("utf-8")
    direct = load_noaa_accessais_file(csv_data, "accessais.csv")
    zipped_buffer = io.BytesIO()
    with zipfile.ZipFile(zipped_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("filtered-export.csv", csv_data)
    zipped = load_noaa_accessais_file(zipped_buffer.getvalue(), "accessais.zip")

    assert len(direct) == 4
    pd.testing.assert_frame_equal(direct, zipped)


@pytest.mark.parametrize(
    ("content", "filename", "message"),
    [
        (b"", "accessais.csv", "vazio"),
        (b"x", "accessais.txt", "Formato não suportado"),
        (b"not a zip", "accessais.zip", "ZIP não pôde ser aberto"),
        (b"bad", "accessais.csv", "campos obrigatórios"),
    ],
)
def test_loader_rejects_empty_unsupported_invalid_zip_or_wrong_schema(content, filename, message):
    with pytest.raises(ValueError, match=message):
        load_noaa_accessais_file(content, filename)


def test_loader_rejects_zip_without_exactly_one_csv():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.csv", "a,b\n1,2")
        archive.writestr("b.csv", "a,b\n3,4")

    with pytest.raises(ValueError, match="exatamente um arquivo CSV"):
        load_noaa_accessais_file(buffer.getvalue(), "accessais.zip")


