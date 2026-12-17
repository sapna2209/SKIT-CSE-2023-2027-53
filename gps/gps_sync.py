
"""
GPS Video Synchronization Module
--------------------------------
Matches video frames with GPS coordinates
using timestamps and linear interpolation.
"""

import csv
import logging
from bisect import bisect_left
from datetime import timedelta, timezone

import cv2

from .gps_cleaning import check_overlap, clean_gps_points, find_gaps

logger = logging.getLogger(__name__)

# Status of each frame -> GPS match
STATUS_EXACT = "exact"                # frame time equals a GPS fix
STATUS_INTERPOLATED = "interpolated"  # between two close fixes
STATUS_EDGE_HOLD = "edge_hold"        # just outside the log, nearest fix reused
STATUS_GAP = "gap"                    # fixes around the frame are too far apart
STATUS_OUT_OF_RANGE = "out_of_range"  # frame is outside the GPS log
STATUS_NO_DATA = "no_data"            # no GPS points at all


def _point_to_location(point):
    return {
        "latitude": round(point.latitude, 7),
        "longitude": round(point.longitude, 7)
    }


def interpolate_gps_with_status(
    gps_points,
    frame_time,
    max_gap_seconds=5.0,
    edge_tolerance_seconds=0.0,
    timestamps=None
):
    """
    Find GPS coordinates for a frame timestamp and say how they were found.

    Cases:
        exact         frame time equals a GPS fix
        interpolated  frame is between two fixes at most
                      max_gap_seconds apart (linear interpolation)
        edge_hold     frame is before the first / after the last fix,
                      but within edge_tolerance_seconds: nearest fix used
        gap           surrounding fixes are more than max_gap_seconds
                      apart: no location is guessed
        out_of_range  frame is outside the log (beyond the tolerance)
        no_data       there are no GPS points

    timestamps:
        Optional precomputed list of point timestamps. Pass it when
        calling this for many frames to avoid rebuilding the list
        every time.

    Returns:
        (location dict or None, status string)
    """

    if not gps_points:
        return None, STATUS_NO_DATA

    if timestamps is None:
        timestamps = [point.timestamp for point in gps_points]

    index = bisect_left(timestamps, frame_time)

    # Exact timestamp match
    if index < len(gps_points) and timestamps[index] == frame_time:
        return _point_to_location(gps_points[index]), STATUS_EXACT

    # Before the first fix
    if index == 0:
        before = (timestamps[0] - frame_time).total_seconds()

        if before <= edge_tolerance_seconds:
            return _point_to_location(gps_points[0]), STATUS_EDGE_HOLD

        return None, STATUS_OUT_OF_RANGE

    # After the last fix
    if index == len(gps_points):
        after = (frame_time - timestamps[-1]).total_seconds()

        if after <= edge_tolerance_seconds:
            return _point_to_location(gps_points[-1]), STATUS_EDGE_HOLD

        return None, STATUS_OUT_OF_RANGE

    previous = gps_points[index - 1]
    following = gps_points[index]

    total_seconds = (
        following.timestamp -
        previous.timestamp
    ).total_seconds()

    # Avoid invalid or large GPS gaps
    if (
        total_seconds <= 0
        or total_seconds > max_gap_seconds
    ):
        return None, STATUS_GAP

    elapsed_seconds = (
        frame_time - previous.timestamp
    ).total_seconds()

    ratio = elapsed_seconds / total_seconds

    # Linear interpolation
    latitude = (
        previous.latitude
        + ratio * (
            following.latitude -
            previous.latitude
        )
    )

    longitude = (
        previous.longitude
        + ratio * (
            following.longitude -
            previous.longitude
        )
    )

    return {
        "latitude": round(latitude, 7),
        "longitude": round(longitude, 7)
    }, STATUS_INTERPOLATED


def interpolate_gps(
    gps_points,
    frame_time,
    max_gap_seconds=5.0,
    edge_tolerance_seconds=0.0
):
    """
    Find GPS coordinates corresponding to a frame timestamp.

    Same behaviour as before (linear interpolation, None when a reliable
    match is unavailable). Use interpolate_gps_with_status() if you also
    need to know why a frame has no location.

    Returns:
        Dictionary containing latitude and longitude,
        or None if a reliable match is unavailable.
    """

    location, _ = interpolate_gps_with_status(
        gps_points,
        frame_time,
        max_gap_seconds,
        edge_tolerance_seconds
    )

    return location


def summarize_sync(results):
    """
    Summarise a list of synchronised frame records.

    Returns:
        Dictionary with frame counts per status, match percentage and
        the longest run of consecutive unmatched frames.
    """

    total = len(results)
    status_counts = {}
    longest_run = 0
    current_run = 0

    for record in results:
        status = record["gps_status"]
        status_counts[status] = status_counts.get(status, 0) + 1

        if record["gps_matched"]:
            current_run = 0
        else:
            current_run += 1
            longest_run = max(longest_run, current_run)

    matched = sum(1 for r in results if r["gps_matched"])

    return {
        "total_frames": total,
        "matched_frames": matched,
        "unmatched_frames": total - matched,
        "match_percent": round(100 * matched / total, 2) if total else 0.0,
        "status_counts": status_counts,
        "longest_unmatched_run_frames": longest_run
    }


def synchronize_video(
    video_path,
    gps_points,
    recording_start_time,
    output_csv="gps_frame_mapping.csv",
    time_offset_seconds=0.0,
    max_gap_seconds=5.0,
    edge_tolerance_seconds=1.0,
    clean=True,
    max_speed_mps=60.0
):
    """
    Synchronize every video frame with GPS coordinates.

    Parameters:
        video_path:
            Path to the input video.

        gps_points:
            List of GPSPoint objects.

        recording_start_time:
            Time when video recording started.
            Must be timezone-aware.

        output_csv:
            CSV output filename.

        time_offset_seconds:
            Optional GPS/video clock adjustment.

        max_gap_seconds:
            Maximum allowed interval between
            surrounding GPS points.

        edge_tolerance_seconds:
            Frames this close to the start/end of the GPS log
            reuse the nearest fix instead of being left empty.
            Use 0 to disable.

        clean:
            Remove invalid, duplicate and spike GPS points first.

        max_speed_mps:
            Speed limit used to detect GPS spikes when clean=True.

    Returns:
        List of synchronized frame records. Each record has
        gps_matched (bool) and gps_status (see STATUS_* constants).
    """

    if recording_start_time.tzinfo is None:
        raise ValueError(
            "Recording start time must include timezone"
        )

    if not gps_points:
        raise ValueError(
            "No GPS points available for synchronization"
        )

    if max_gap_seconds <= 0:
        raise ValueError(
            "max_gap_seconds must be greater than zero"
        )

    if edge_tolerance_seconds < 0:
        raise ValueError(
            "edge_tolerance_seconds cannot be negative"
        )

    # Normalize recording time to UTC
    recording_start_time = (
        recording_start_time.astimezone(timezone.utc)
    )

    if clean:
        gps_points, _ = clean_gps_points(
            gps_points,
            max_speed_mps=max_speed_mps
        )

        if not gps_points:
            raise ValueError(
                "No valid GPS points left after cleaning"
            )
    else:
        # Sort GPS records chronologically
        gps_points = sorted(
            gps_points,
            key=lambda point: point.timestamp
        )

    capture = cv2.VideoCapture(str(video_path))

    if not capture.isOpened():
        raise ValueError(
            f"Unable to open video: {video_path}"
        )

    results = []

    try:

        fps = capture.get(cv2.CAP_PROP_FPS)

        total_frames = int(
            capture.get(cv2.CAP_PROP_FRAME_COUNT)
        )

        if fps <= 0 or total_frames <= 0:
            raise ValueError(
                "Invalid video FPS or frame count"
            )

        video_start = recording_start_time + timedelta(
            seconds=time_offset_seconds
        )
        video_end = video_start + timedelta(
            seconds=total_frames / fps
        )

        # Warn about problems in the GPS log itself
        if check_overlap(gps_points, video_start, video_end) == 0:
            logger.warning(
                "GPS log does not overlap the video "
                "(GPS %s to %s, video %s to %s). "
                "Check recording_start_time and time_offset_seconds.",
                gps_points[0].timestamp.isoformat(),
                gps_points[-1].timestamp.isoformat(),
                video_start.isoformat(),
                video_end.isoformat()
            )

        for gap in find_gaps(gps_points, min_gap_seconds=2.0):
            logger.warning(
                "GPS gap of %.1f s between %s and %s",
                gap.duration_seconds,
                gap.start.isoformat(),
                gap.end.isoformat()
            )

        # Build the timestamp list once, not once per frame
        timestamps = [point.timestamp for point in gps_points]

        for frame_number in range(total_frames):

            # Calculate frame timestamp
            frame_time = (
                recording_start_time
                + timedelta(
                    seconds=(
                        frame_number / fps
                        + time_offset_seconds
                    )
                )
            )

            # Find corresponding GPS location
            location, status = interpolate_gps_with_status(
                gps_points,
                frame_time,
                max_gap_seconds,
                edge_tolerance_seconds,
                timestamps
            )

            results.append({

                "frame_number": frame_number,

                "timestamp": frame_time.isoformat(),

                "latitude": (
                    location["latitude"]
                    if location else None
                ),

                "longitude": (
                    location["longitude"]
                    if location else None
                ),

                "gps_matched": (
                    location is not None
                ),

                "gps_status": status
            })

    finally:
        capture.release()

    summary = summarize_sync(results)

    logger.info(
        "GPS sync: %d/%d frames matched (%.1f%%), status counts: %s",
        summary["matched_frames"],
        summary["total_frames"],
        summary["match_percent"],
        summary["status_counts"]
    )

    # Export results to CSV
    with open(
        output_csv,
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        fieldnames = [
            "frame_number",
            "timestamp",
            "latitude",
            "longitude",
            "gps_matched",
            "gps_status"
        ]

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames
        )

        writer.writeheader()
        writer.writerows(results)

    return results
