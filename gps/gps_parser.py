"""
GPS Parser Module
-----------------
Supported formats:
1. Excel GPS logs (.xlsx)
2. GPX files (.gpx)
3. NMEA files (.nmea, .log, .txt)

Excel timestamps without timezone information are interpreted as
Indian Standard Time (IST) and converted to UTC internally.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import warnings

import gpxpy
import pandas as pd
import pynmea2


IST = "Asia/Kolkata"
UTC = timezone.utc


@dataclass
class GPSPoint:
    """Standard GPS record."""

    timestamp: datetime
    latitude: float
    longitude: float
    altitude: float | None = None
    speed_mps: float | None = None
    accuracy_m: float | None = None


def validate_coordinates(latitude, longitude):
    """Validate GPS latitude and longitude."""

    latitude = float(latitude)
    longitude = float(longitude)

    if not (-90 <= latitude <= 90):
        raise ValueError("Invalid latitude")

    if not (-180 <= longitude <= 180):
        raise ValueError("Invalid longitude")

    return latitude, longitude


def _to_utc_timestamp(value):
    """
    Convert a timestamp to a timezone-aware UTC timestamp.

    Naive timestamps are interpreted as IST.
    Already-aware timestamps retain their original timezone
    and are converted to UTC.
    """

    timestamp = pd.Timestamp(value)

    if pd.isna(timestamp):
        raise ValueError("Invalid timestamp")

    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize(
            IST,
            ambiguous="NaT",
            nonexistent="NaT"
        )

    if pd.isna(timestamp):
        raise ValueError("Ambiguous or nonexistent IST timestamp")

    return timestamp.tz_convert("UTC")


# ------------------------------------------------------------------
# Excel GPS parser
# ------------------------------------------------------------------

def load_gps_log(file_path):
    """
    Load the first sheet of an Excel GPS log.

    Returns:
        Raw pandas DataFrame.
    """

    path = Path(file_path)

    if not path.exists():
        raise FileNotFoundError(
            f"GPS Excel file not found: {path}"
        )

    if path.suffix.lower() != ".xlsx":
        raise ValueError(
            "GPS log must be an .xlsx Excel file"
        )

    try:
        df = pd.read_excel(
            path,
            engine="openpyxl"
        )
    except Exception as exc:
        raise ValueError(
            f"Unable to read GPS Excel file: {exc}"
        ) from exc

    if df.empty:
        raise ValueError(
            "GPS Excel file contains no data rows"
        )

    return df


def clean_gps_log(df, gap_warning_seconds=2.0):
    """
    Standardize and clean an Excel GPS DataFrame.

    Required columns:
        Timestamp
        Latitude
        Longitude

    Optional columns:
        Altitude_m
        Speed_mps
        Accuracy_m

    Invalid rows and duplicate timestamps are removed.
    Timestamps are converted to UTC.
    """

    if df is None or df.empty:
        raise ValueError("GPS data is empty")

    df = df.copy()

    # Normalize column names, ignoring case and spaces.
    def normalize_column(name):
        return (
            str(name)
            .strip()
            .lower()
            .replace(" ", "")
            .replace("-", "")
            .replace("_", "")
        )

    column_map = {
        "timestamp": "timestamp",
        "latitude": "latitude",
        "longitude": "longitude",
        "altitudem": "altitude_m",
        "speedmps": "speed_mps",
        "accuracym": "accuracy_m",
    }

    rename_map = {}

    for column in df.columns:
        normalized = normalize_column(column)

        if normalized in column_map:
            rename_map[column] = column_map[normalized]

    df = df.rename(columns=rename_map)

    # Detect duplicate columns after standardization.
    if df.columns.duplicated().any():
        raise ValueError(
            "GPS Excel file contains duplicate standardized columns"
        )

    required = ["timestamp", "latitude", "longitude"]

    missing = [
        column for column in required
        if column not in df.columns
    ]

    if missing:
        raise ValueError(
            "GPS Excel file is missing required columns: "
            + ", ".join(missing)
        )

    # Parse timestamps individually so mixed timezone-aware
    # and timezone-naive values can be handled safely.
    converted_timestamps = []

    for value in df["timestamp"]:
        try:
            converted_timestamps.append(
                _to_utc_timestamp(value)
            )
        except (ValueError, TypeError, OverflowError):
            converted_timestamps.append(pd.NaT)

    df["timestamp"] = pd.to_datetime(
        converted_timestamps,
        utc=True
    )

    # Convert coordinate columns to numeric values.
    df["latitude"] = pd.to_numeric(
        df["latitude"],
        errors="coerce"
    )

    df["longitude"] = pd.to_numeric(
        df["longitude"],
        errors="coerce"
    )

    # Convert optional numeric columns.
    optional_columns = [
        "altitude_m",
        "speed_mps",
        "accuracy_m"
    ]

    for column in optional_columns:
        if column in df.columns:
            df[column] = pd.to_numeric(
                df[column],
                errors="coerce"
            )

    # Remove rows with missing timestamps or coordinates.
    df = df.dropna(
        subset=["timestamp", "latitude", "longitude"]
    )

    # Remove invalid coordinate ranges.
    valid_coordinates = (
        df["latitude"].between(-90, 90)
        & df["longitude"].between(-180, 180)
    )

    df = df[valid_coordinates].copy()

    if df.empty:
        raise ValueError(
            "GPS Excel file contains no valid GPS records"
        )

    # Sort chronologically and retain the first record
    # when multiple records have the same timestamp.
    df = df.sort_values("timestamp")

    df = df.drop_duplicates(
        subset=["timestamp"],
        keep="first"
    )

    df = df.reset_index(drop=True)

    # Warn about gaps in the GPS recording.
    if gap_warning_seconds is not None and len(df) > 1:
        gaps = df["timestamp"].diff().dt.total_seconds()

        large_gaps = gaps[
            gaps > gap_warning_seconds
        ]

        if not large_gaps.empty:
            warnings.warn(
                f"GPS log contains {len(large_gaps)} time gap(s) "
                f"greater than {gap_warning_seconds} seconds.",
                UserWarning
            )

    return df


def to_video_time(df, recording_start, video_duration_sec=None):
    """
    Convert absolute GPS timestamps into video-relative seconds.

    recording_start:
        Timezone-aware datetime, or naive datetime interpreted as IST.

    video_duration_sec:
        Optional video duration. When supplied, records outside
        the video duration are removed.

    Returns:
        DataFrame containing video_time_sec, latitude, longitude,
        and available optional GPS columns.
    """

    if df is None or df.empty:
        raise ValueError("GPS data is empty")

    start_time = _to_utc_timestamp(recording_start)

    result = df.copy()

    result["timestamp"] = pd.to_datetime(
        result["timestamp"],
        utc=True,
        errors="coerce"
    )

    result = result.dropna(
        subset=["timestamp"]
    ).copy()

    result["video_time_sec"] = (
        result["timestamp"] - start_time
    ).dt.total_seconds()

    # Keep only GPS records within the video recording period.
    result = result[
        result["video_time_sec"] >= 0
    ].copy()

    if video_duration_sec is not None:
        if video_duration_sec < 0:
            raise ValueError(
                "Video duration cannot be negative"
            )

        result = result[
            result["video_time_sec"] <= video_duration_sec
        ].copy()

    columns = [
        "video_time_sec",
        "latitude",
        "longitude"
    ]

    for optional in [
        "altitude_m",
        "speed_mps",
        "accuracy_m"
    ]:
        if optional in result.columns:
            columns.append(optional)

    result = result[columns].reset_index(drop=True)

    if result.empty:
        raise ValueError(
            "GPS timestamps do not overlap the video recording period"
        )

    return result


def parse_excel_gps(file_path, gap_warning_seconds=2.0):
    """
    Convenience function to load and clean an Excel GPS log.

    Returns:
        List of GPSPoint objects with UTC timestamps.
    """

    df = load_gps_log(file_path)

    df = clean_gps_log(
        df,
        gap_warning_seconds=gap_warning_seconds
    )

    points = []

    for _, row in df.iterrows():
        points.append(
            GPSPoint(
                timestamp=row["timestamp"].to_pydatetime(),
                latitude=float(row["latitude"]),
                longitude=float(row["longitude"]),
                altitude=(
                    float(row["altitude_m"])
                    if "altitude_m" in df.columns
                    and pd.notna(row["altitude_m"])
                    else None
                ),
                speed_mps=(
                    float(row["speed_mps"])
                    if "speed_mps" in df.columns
                    and pd.notna(row["speed_mps"])
                    else None
                ),
                accuracy_m=(
                    float(row["accuracy_m"])
                    if "accuracy_m" in df.columns
                    and pd.notna(row["accuracy_m"])
                    else None
                )
            )
        )

    return points


# ------------------------------------------------------------------
# Existing GPX parser
# ------------------------------------------------------------------

def parse_gpx(file_path):
    """Parse GPS points from a GPX file."""

    points = []

    try:
        with open(file_path, "r", encoding="utf-8") as file:
            gpx = gpxpy.parse(file)

    except gpxpy.gpx.GPXXMLSyntaxException as exc:
        raise ValueError(
            f"Unable to parse GPX file: {exc}"
        ) from exc

    for track in gpx.tracks:
        for segment in track.segments:
            for point in segment.points:

                if point.time is None:
                    continue

                timestamp = point.time

                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)

                latitude, longitude = validate_coordinates(
                    point.latitude,
                    point.longitude
                )

                points.append(
                    GPSPoint(
                        timestamp=timestamp.astimezone(UTC),
                        latitude=latitude,
                        longitude=longitude,
                        altitude=point.elevation
                    )
                )

    return sorted(
        points,
        key=lambda p: p.timestamp
    )

# ------------------------------------------------------------------
# Existing NMEA parser
# ------------------------------------------------------------------

def parse_nmea(file_path):
    """
    Parse NMEA GPS records using valid RMC sentences.
    """

    points = []

    with open(file_path, "r", encoding="utf-8-sig") as file:

        for line in file:
            line = line.strip()

            if not line.startswith("$"):
                continue

            try:
                message = pynmea2.parse(
                    line,
                    check=("*" in line)
                )

                if message.sentence_type != "RMC":
                    continue

                if message.status != "A":
                    continue
                # Skip RMC records with missing coordinates.
                if not message.lat or not message.lon:
                    continue
                timestamp = datetime.combine(
                    message.datestamp,
                    message.timestamp,
                    tzinfo=UTC
                )

                latitude, longitude = validate_coordinates(
                    message.latitude,
                    message.longitude
                )

                points.append(
                    GPSPoint(
                        timestamp=timestamp,
                        latitude=latitude,
                        longitude=longitude
                    )
                )

            except (
                pynmea2.ParseError,
                ValueError,
                TypeError,
                AttributeError
            ):
                continue

    return sorted(
        points,
        key=lambda p: p.timestamp
    )


# ------------------------------------------------------------------
# Automatic GPS file parser
# ------------------------------------------------------------------

def parse_gps_file(file_path):
    """
    Automatically detect GPS file format.

    Supported:
        .xlsx
        .gpx
        .nmea
        .log
        .txt
    """

    extension = Path(file_path).suffix.lower()

    if extension == ".xlsx":
        return parse_excel_gps(file_path)

    if extension == ".gpx":
        return parse_gpx(file_path)

    if extension in (".nmea", ".log", ".txt"):
        return parse_nmea(file_path)

    raise ValueError(
        f"Unsupported GPS file format: {extension}"
    )
