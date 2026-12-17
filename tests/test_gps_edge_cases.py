"""
Unit Tests for GPS Edge Cases
-----------------------------
Missing GPS points, gaps, interpolation limits, bad fixes,
and file-level problems.

Run from the project root:
    python -m unittest tests.test_gps_edge_cases -v
"""

import csv
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

from gps.gps_cleaning import (
    check_overlap,
    clean_gps_points,
    find_gaps,
    haversine_m,
)
from gps.gps_parser import GPSPoint, parse_gpx, parse_gps_file, parse_nmea
from gps.gps_sync import (
    STATUS_EDGE_HOLD,
    STATUS_EXACT,
    STATUS_GAP,
    STATUS_INTERPOLATED,
    STATUS_NO_DATA,
    STATUS_OUT_OF_RANGE,
    interpolate_gps,
    interpolate_gps_with_status,
    summarize_sync,
    synchronize_video,
)

START = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)


def make_points(offsets, lat0=26.9124, lon0=75.7873, step=0.0001):
    """GPS points at the given second offsets, moving north."""
    return [
        GPSPoint(
            timestamp=START + timedelta(seconds=s),
            latitude=lat0 + i * step,
            longitude=lon0,
        )
        for i, s in enumerate(offsets)
    ]


class TestInterpolationStatus(unittest.TestCase):

    def setUp(self):
        self.points = make_points([0, 1, 2, 3])

    def at(self, seconds, **kwargs):
        return interpolate_gps_with_status(
            self.points, START + timedelta(seconds=seconds), **kwargs
        )

    def test_exact(self):
        location, status = self.at(2)
        self.assertEqual(status, STATUS_EXACT)
        self.assertAlmostEqual(location["latitude"], 26.9126, places=6)

    def test_interpolated_midpoint(self):
        location, status = self.at(1.5)
        self.assertEqual(status, STATUS_INTERPOLATED)
        self.assertAlmostEqual(location["latitude"], 26.91255, places=6)

    def test_no_data(self):
        location, status = interpolate_gps_with_status([], START)
        self.assertIsNone(location)
        self.assertEqual(status, STATUS_NO_DATA)

    def test_before_range_default_is_none(self):
        location, status = self.at(-0.5)
        self.assertIsNone(location)
        self.assertEqual(status, STATUS_OUT_OF_RANGE)

    def test_after_range_default_is_none(self):
        location, status = self.at(3.5)
        self.assertIsNone(location)
        self.assertEqual(status, STATUS_OUT_OF_RANGE)

    def test_edge_hold_before_first(self):
        location, status = self.at(-0.5, edge_tolerance_seconds=1.0)
        self.assertEqual(status, STATUS_EDGE_HOLD)
        self.assertAlmostEqual(location["latitude"], 26.9124, places=6)

    def test_edge_hold_after_last(self):
        location, status = self.at(3.8, edge_tolerance_seconds=1.0)
        self.assertEqual(status, STATUS_EDGE_HOLD)
        self.assertAlmostEqual(location["latitude"], 26.9127, places=6)

    def test_edge_tolerance_exceeded(self):
        location, status = self.at(5.0, edge_tolerance_seconds=1.0)
        self.assertIsNone(location)
        self.assertEqual(status, STATUS_OUT_OF_RANGE)

    def test_wrapper_matches_status_version(self):
        frame = START + timedelta(seconds=1.5)
        self.assertEqual(
            interpolate_gps(self.points, frame),
            interpolate_gps_with_status(self.points, frame)[0],
        )


class TestMissingGPSPoints(unittest.TestCase):
    """Fixes at 0, 1, 2 then a 10 s hole, then 12, 13."""

    def setUp(self):
        self.points = make_points([0, 1, 2, 12, 13])

    def test_frame_inside_hole_is_not_guessed(self):
        location, status = interpolate_gps_with_status(
            self.points, START + timedelta(seconds=7), max_gap_seconds=5.0
        )
        self.assertIsNone(location)
        self.assertEqual(status, STATUS_GAP)

    def test_hole_interpolated_if_limit_raised(self):
        location, status = interpolate_gps_with_status(
            self.points, START + timedelta(seconds=7), max_gap_seconds=15.0
        )
        self.assertEqual(status, STATUS_INTERPOLATED)
        self.assertIsNotNone(location)

    def test_frames_beside_hole_still_match(self):
        _, before = interpolate_gps_with_status(
            self.points, START + timedelta(seconds=1.5))
        _, after = interpolate_gps_with_status(
            self.points, START + timedelta(seconds=12.5))
        self.assertEqual(before, STATUS_INTERPOLATED)
        self.assertEqual(after, STATUS_INTERPOLATED)

    def test_single_point_log(self):
        one = make_points([5])
        _, exact = interpolate_gps_with_status(one, START + timedelta(seconds=5))
        _, near = interpolate_gps_with_status(
            one, START + timedelta(seconds=5.4), edge_tolerance_seconds=1.0)
        _, far = interpolate_gps_with_status(one, START)
        self.assertEqual(exact, STATUS_EXACT)
        self.assertEqual(near, STATUS_EDGE_HOLD)
        self.assertEqual(far, STATUS_OUT_OF_RANGE)

    def test_find_gaps(self):
        gaps = find_gaps(self.points, min_gap_seconds=2.0)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0].duration_seconds, 10.0)

    def test_find_gaps_none_for_continuous_log(self):
        self.assertEqual(find_gaps(make_points([0, 1, 2, 3])), [])


class TestCleaning(unittest.TestCase):

    def test_empty_input(self):
        cleaned, report = clean_gps_points([])
        self.assertEqual(cleaned, [])
        self.assertEqual(report.total_in, 0)

    def test_drops_invalid_coordinates(self):
        points = make_points([0, 1, 2, 3, 4, 5])
        points[1].latitude = float("nan")
        points[2].latitude = None
        points[3].latitude = 95.0          # out of range
        points[4].latitude = 0.0           # (0, 0) null island
        points[4].longitude = 0.0
        cleaned, report = clean_gps_points(points)
        self.assertEqual(report.dropped_invalid, 4)
        self.assertEqual(len(cleaned), 2)

    def test_drops_naive_timestamp(self):
        points = make_points([0, 1])
        points[1].timestamp = datetime(2026, 11, 1, 10, 0, 1)  # no tzinfo
        cleaned, report = clean_gps_points(points)
        self.assertEqual(report.dropped_invalid, 1)
        self.assertEqual(len(cleaned), 1)

    def test_removes_duplicate_timestamps_and_sorts(self):
        points = make_points([3, 1, 1, 2])
        cleaned, report = clean_gps_points(points)
        self.assertEqual(report.dropped_duplicate, 1)
        times = [p.timestamp for p in cleaned]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(cleaned), 3)

    def test_removes_gps_spike(self):
        points = make_points([0, 1, 2, 3, 4])
        points[2].latitude += 1.0          # ~111 km jump in 1 s
        cleaned, report = clean_gps_points(points)
        self.assertEqual(report.dropped_spike, 1)
        self.assertEqual(len(cleaned), 4)

    def test_bad_first_point_does_not_wipe_the_log(self):
        points = make_points([0, 1, 2, 3, 4, 5, 6])
        points[0].latitude += 1.0          # wrong first fix
        cleaned, _ = clean_gps_points(points, max_consecutive_rejects=3)
        self.assertGreaterEqual(len(cleaned), 3)
        # the wrong first fix must not survive
        self.assertTrue(all(p.latitude < 27.0 for p in cleaned))

    def test_normal_driving_speed_kept(self):
        # 0.0001 deg lat ~ 11 m per second ~ 40 km/h
        cleaned, report = clean_gps_points(make_points(range(10)))
        self.assertEqual(report.dropped_total, 0)
        self.assertEqual(len(cleaned), 10)

    def test_haversine_known_distance(self):
        # 1 degree of latitude is about 111.2 km
        self.assertAlmostEqual(haversine_m(0, 0, 1, 0), 111195, delta=200)


class TestOverlap(unittest.TestCase):

    def test_overlap_seconds(self):
        points = make_points([0, 10])
        overlap = check_overlap(
            points, START + timedelta(seconds=5), START + timedelta(seconds=20))
        self.assertEqual(overlap, 5.0)

    def test_no_overlap(self):
        points = make_points([0, 10])
        overlap = check_overlap(
            points, START + timedelta(seconds=60), START + timedelta(seconds=70))
        self.assertEqual(overlap, 0.0)

    def test_empty_log(self):
        self.assertEqual(check_overlap([], START, START), 0.0)


class TestSummary(unittest.TestCase):

    def test_summary_counts(self):
        results = [
            {"gps_matched": True, "gps_status": STATUS_EXACT},
            {"gps_matched": False, "gps_status": STATUS_GAP},
            {"gps_matched": False, "gps_status": STATUS_GAP},
            {"gps_matched": True, "gps_status": STATUS_INTERPOLATED},
        ]
        summary = summarize_sync(results)
        self.assertEqual(summary["matched_frames"], 2)
        self.assertEqual(summary["match_percent"], 50.0)
        self.assertEqual(summary["longest_unmatched_run_frames"], 2)
        self.assertEqual(summary["status_counts"][STATUS_GAP], 2)

    def test_summary_empty(self):
        self.assertEqual(summarize_sync([])["match_percent"], 0.0)


class TestSynchronizeVideo(unittest.TestCase):
    """End-to-end on a tiny synthetic 6 s video at 5 fps (30 frames)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.video = os.path.join(cls.tmp.name, "test.avi")
        writer = cv2.VideoWriter(
            cls.video, cv2.VideoWriter_fourcc(*"MJPG"), 5, (32, 32))
        for _ in range(30):
            writer.write(np.zeros((32, 32, 3), dtype=np.uint8))
        writer.release()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_sync(self, points, **kwargs):
        out = os.path.join(self.tmp.name, "out.csv")
        return synchronize_video(self.video, points, START, output_csv=out, **kwargs)

    def test_full_coverage(self):
        results = self.run_sync(make_points([0, 1, 2, 3, 4, 5, 6]))
        self.assertEqual(len(results), 30)
        self.assertTrue(all(r["gps_matched"] for r in results))

    def test_gap_in_middle_leaves_unmatched_frames(self):
        results = self.run_sync(make_points([0, 1, 2, 6]), max_gap_seconds=2.0)
        statuses = {r["gps_status"] for r in results}
        self.assertIn(STATUS_GAP, statuses)
        gap_frames = [r for r in results if r["gps_status"] == STATUS_GAP]
        self.assertTrue(all(r["latitude"] is None for r in gap_frames))

    def test_log_starts_late_uses_edge_hold(self):
        # first fix at 0.5 s: frame 0 (t=0) is within 1 s tolerance
        results = self.run_sync(make_points([0.5, 1.5, 2.5, 3.5, 4.5, 5.5]))
        self.assertEqual(results[0]["gps_status"], STATUS_EDGE_HOLD)
        self.assertTrue(results[0]["gps_matched"])

    def test_no_overlap_warns_and_matches_nothing(self):
        far = [
            GPSPoint(START + timedelta(hours=2, seconds=s), 26.9 + s * 1e-4, 75.7)
            for s in range(5)
        ]
        with self.assertLogs("gps.gps_sync", level="WARNING") as logs:
            results = self.run_sync(far)
        self.assertTrue(any("does not overlap" in m for m in logs.output))
        self.assertFalse(any(r["gps_matched"] for r in results))

    def test_csv_has_status_column(self):
        self.run_sync(make_points([0, 1, 2, 3, 4, 5, 6]))
        with open(os.path.join(self.tmp.name, "out.csv"), encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertIn("gps_status", rows[0])
        self.assertEqual(len(rows), 30)

    def test_all_points_invalid_raises(self):
        bad = make_points([0, 1, 2])
        for p in bad:
            p.latitude = 200.0
        with self.assertRaises(ValueError):
            self.run_sync(bad)

    def test_empty_gps_raises(self):
        with self.assertRaises(ValueError):
            self.run_sync([])

    def test_naive_start_time_raises(self):
        with self.assertRaises(ValueError):
            synchronize_video(
                self.video, make_points([0, 1]), datetime(2026, 11, 1, 10, 0, 0))

    def test_missing_video_raises(self):
        with self.assertRaises(ValueError):
            synchronize_video(
                "does_not_exist.mp4", make_points([0, 1]), START)

    def test_spike_removed_before_sync(self):
        points = make_points([0, 1, 2, 3, 4, 5, 6])
        points[3].latitude += 1.0
        results = self.run_sync(points)
        lats = [r["latitude"] for r in results if r["latitude"] is not None]
        self.assertLess(max(lats) - min(lats), 0.01)   # no 1-degree jump


GPX_TEMPLATE = """<?xml version="1.0"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
<trk><trkseg>{points}</trkseg></trk></gpx>"""


class TestParserEdgeCases(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_gpx_skips_points_without_time_or_with_bad_coords(self):
        points = (
            '<trkpt lat="26.9" lon="75.7"><time>2026-11-01T10:00:00Z</time></trkpt>'
            '<trkpt lat="26.9001" lon="75.7"></trkpt>'                      # no time
            '<trkpt lat="26.9002" lon="75.7"><time>2026-11-01T10:00:02Z</time></trkpt>'
        )
        path = self.write("a.gpx", GPX_TEMPLATE.format(points=points))
        result = parse_gpx(path)
        self.assertEqual(len(result), 2)

    def test_gpx_out_of_range_point_does_not_abort_file(self):
        points = (
            '<trkpt lat="26.9" lon="75.7"><time>2026-11-01T10:00:00Z</time></trkpt>'
            '<trkpt lat="26.9" lon="75.7"><time>2026-11-01T10:00:01Z</time></trkpt>'
        )
        path = self.write("b.gpx", GPX_TEMPLATE.format(points=points))
        self.assertEqual(len(parse_gpx(path)), 2)

    def test_gpx_empty_track_returns_empty_list(self):
        path = self.write("c.gpx", GPX_TEMPLATE.format(points=""))
        self.assertEqual(parse_gpx(path), [])

    def test_gpx_corrupt_file_raises_value_error(self):
        path = self.write("d.gpx", "this is not xml")
        with self.assertRaises(ValueError):
            parse_gpx(path)

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            parse_gps_file(os.path.join(self.tmp.name, "nope.gpx"))
        with self.assertRaises(FileNotFoundError):
            parse_gps_file(os.path.join(self.tmp.name, "nope.nmea"))

    def test_unsupported_extension_raises(self):
        path = self.write("e.csv", "x")
        with self.assertRaises(ValueError):
            parse_gps_file(path)

    def test_nmea_skips_no_fix_and_garbage_lines(self):
        text = "\n".join([
            "garbage line",
            "$GPRMC,100000,V,,,,,,,011126,,,N",                    # no fix
            "$GPRMC,100001,A,2654.7440,N,07547.2380,E,5.0,0.0,011126,,,A",
            "$GPRMC,100002,A,,,,,5.0,0.0,011126,,,A",              # empty position
            "$GPRMC,100003,A,2654.7450,N,07547.2380,E,5.0,0.0,011126,,,A",
            "$GPRMC,broken",
        ])
        path = self.write("f.nmea", text)
        self.assertEqual(len(parse_nmea(path)), 2)

    def test_nmea_no_valid_lines_returns_empty(self):
        path = self.write("g.nmea", "hello\nworld\n")
        self.assertEqual(parse_nmea(path), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
