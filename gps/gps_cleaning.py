"""
GPS Cleaning and Gap Detection
------------------------------
Edge-case handling for raw GPS fixes before they are synchronised
with video frames (Sprint 2, Week 17).

Handles:
    - missing / NaN / out-of-range coordinates
    - (0, 0) "null island" fixes that some receivers emit with no fix
    - naive (timezone-less) timestamps
    - duplicate timestamps
    - impossible position jumps (GPS spikes)
    - gaps in the GPS log (missing fixes)
    - GPS log that does not overlap the video time range
"""

import logging
import math
from dataclasses import dataclass
from datetime import datetime

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6_371_000.0


@dataclass
class CleaningReport:
    """What clean_gps_points() did to the input."""

    total_in: int = 0
    kept: int = 0
    dropped_invalid: int = 0
    dropped_duplicate: int = 0
    dropped_spike: int = 0

    @property
    def dropped_total(self):
        return (
            self.dropped_invalid
            + self.dropped_duplicate
            + self.dropped_spike
        )


@dataclass
class GPSGap:
    """A stretch of time with no GPS fix."""

    start: datetime
    end: datetime
    duration_seconds: float


def haversine_m(lat1, lon1, lat2, lon2):
    """Distance in metres between two lat/lon points."""

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2)
        * math.sin(d_lambda / 2) ** 2
    )

    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _is_valid_point(point):
    """True if the point has a usable timestamp and coordinates."""

    timestamp = getattr(point, "timestamp", None)

    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
        return False

    latitude = getattr(point, "latitude", None)
    longitude = getattr(point, "longitude", None)

    if latitude is None or longitude is None:
        return False

    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return False

    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return False

    if not -90 <= latitude <= 90:
        return False

    if not -180 <= longitude <= 180:
        return False

    # Receivers without a fix often report exactly (0, 0)
    if latitude == 0 and longitude == 0:
        return False

    return True


def clean_gps_points(
    gps_points,
    max_speed_mps=60.0,
    max_consecutive_rejects=3
):
    """
    Remove unusable GPS fixes.

    Steps:
        1. drop points with bad timestamp or coordinates
        2. sort by time and drop duplicate timestamps (first one wins)
        3. drop spikes: a fix that implies a speed above
           max_speed_mps (default 60 m/s = 216 km/h) from the
           last accepted fix

    max_consecutive_rejects prevents a bad FIRST point from causing
    every later point to be rejected: after that many rejections in a
    row, the next point is accepted as the new reference.

    Returns:
        (cleaned_points, CleaningReport)
    """

    report = CleaningReport(total_in=len(gps_points or []))

    if not gps_points:
        return [], report

    valid = []

    for point in gps_points:
        if _is_valid_point(point):
            valid.append(point)
        else:
            report.dropped_invalid += 1

    valid.sort(key=lambda p: p.timestamp)

    # Remove duplicate timestamps
    unique = []
    last_timestamp = None

    for point in valid:
        if point.timestamp == last_timestamp:
            report.dropped_duplicate += 1
            continue

        unique.append(point)
        last_timestamp = point.timestamp

    # Remove position spikes
    cleaned = []
    rejects_in_row = 0

    for point in unique:

        if not cleaned:
            cleaned.append(point)
            continue

        previous = cleaned[-1]

        seconds = (
            point.timestamp - previous.timestamp
        ).total_seconds()

        distance = haversine_m(
            previous.latitude,
            previous.longitude,
            point.latitude,
            point.longitude
        )

        speed = distance / seconds if seconds > 0 else float("inf")

        if speed > max_speed_mps and rejects_in_row < max_consecutive_rejects:
            report.dropped_spike += 1
            rejects_in_row += 1
            continue

        # Everything after the first point looked like a spike, so the
        # first point itself was the outlier: replace it.
        if rejects_in_row >= max_consecutive_rejects and len(cleaned) == 1:
            report.dropped_spike += 1
            cleaned.clear()

        cleaned.append(point)
        rejects_in_row = 0

    report.kept = len(cleaned)

    if report.dropped_total:
        logger.warning(
            "GPS cleaning dropped %d of %d points "
            "(invalid=%d, duplicate=%d, spike=%d)",
            report.dropped_total,
            report.total_in,
            report.dropped_invalid,
            report.dropped_duplicate,
            report.dropped_spike
        )

    return cleaned, report


def find_gaps(gps_points, min_gap_seconds=2.0):
    """
    Find stretches where consecutive fixes are further apart than
    min_gap_seconds. Expects points sorted by time.

    Returns:
        List of GPSGap objects.
    """

    gaps = []

    for previous, following in zip(gps_points, gps_points[1:]):

        seconds = (
            following.timestamp - previous.timestamp
        ).total_seconds()

        if seconds > min_gap_seconds:
            gaps.append(
                GPSGap(
                    start=previous.timestamp,
                    end=following.timestamp,
                    duration_seconds=seconds
                )
            )

    return gaps


def check_overlap(gps_points, video_start, video_end):
    """
    Check whether the GPS log overlaps the video time range.

    Returns:
        Overlap in seconds (0.0 means no overlap).
    """

    if not gps_points:
        return 0.0

    overlap_start = max(gps_points[0].timestamp, video_start)
    overlap_end = min(gps_points[-1].timestamp, video_end)

    return max(0.0, (overlap_end - overlap_start).total_seconds())
