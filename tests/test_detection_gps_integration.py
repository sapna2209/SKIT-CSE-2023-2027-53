
import csv
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

from gps.gps_parser import GPSPoint


# Import video detection module.
VIDEO_DIR = os.path.abspath("video processing")

if VIDEO_DIR not in sys.path:
    sys.path.insert(0, VIDEO_DIR)

import video_detection_fast as vd


class FakeBoxes:
    def __init__(self, xyxy, conf):
        self.xyxy = np.array(xyxy, dtype=float).reshape(-1, 4)
        self.conf = np.array(conf, dtype=float)

    def __len__(self):
        return len(self.conf)


class FakeResult:
    def __init__(self, frame, boxes):
        self.boxes = boxes
        self.orig_shape = frame.shape[:2]
        self.frame = frame

    def plot(self):
        return self.frame.copy()


class FakeModel:
    def predict(self, frames, **kwargs):
        results = []

        for frame in frames:
            boxes = FakeBoxes(
                [[100, 100, 200, 200]],
                [0.90]
            )
            results.append(FakeResult(frame, boxes))

        return results


def test_detection_receives_and_stores_gps():
    with tempfile.TemporaryDirectory() as tmp:
        video_path = os.path.join(tmp, "gps_test.mp4")
        db_path = os.path.join(tmp, "test.db")
        output_dir = os.path.join(tmp, "output")

        # Create a 10-second video at 10 FPS.
        video_writer = cv2.VideoWriter(
            video_path,
            cv2.VideoWriter_fourcc(*"mp4v"),
            10,
            (640, 480)
        )

        assert video_writer.isOpened(), "Could not create test video"

        try:
            for _ in range(100):
                frame = np.full(
                    (480, 640, 3),
                    90,
                    dtype=np.uint8
                )
                video_writer.write(frame)
        finally:
            video_writer.release()

        # Initialize database schema.
        schema_path = os.path.abspath(
            os.path.join("database", "schema.sql")
        )

        assert os.path.exists(schema_path), "Database schema not found"

        with closing(sqlite3.connect(db_path)) as conn:
            with open(schema_path, encoding="utf-8") as schema:
                conn.executescript(schema.read())
            conn.commit()

        # Use the same DatabaseManager imported by the detection module.
        db = vd.DatabaseManager(db_path)

        # Recording starts at 12:00 UTC.
        start = datetime(
            2026, 12, 17, 12, 0, 0,
            tzinfo=timezone.utc
        )

        # GPS points cover the complete video.
        gps_points = [
            GPSPoint(start, 26.9124, 75.7873),
            GPSPoint(
                start + timedelta(seconds=10),
                26.9134,
                75.7883
            ),
        ]

        summary = vd.process_video(
            video_path=video_path,
            model=FakeModel(),
            db=db,
            out_dir=output_dir,
            interval=10,
            batch_size=4,
            gps_points=gps_points,
            recording_start_time=start,
            max_gps_gap_seconds=15,
            gps_edge_tolerance_seconds=0,
        )

        # 1. Verify GPS points were saved.
        assert summary["gps_points_saved"] == 2

        # 2. Verify detections received GPS coordinates.
        assert summary["detections_saved"] > 0
        assert summary["gps_matched_detections"] > 0

        # 3. Verify CSV output.
        csv_path = os.path.join(output_dir, "detections.csv")

        with open(
            csv_path,
            newline="",
            encoding="utf-8"
        ) as file:
            rows = list(csv.DictReader(file))

        assert rows
        assert all(row["latitude"] != "" for row in rows)
        assert all(row["longitude"] != "" for row in rows)

        # 4. Verify JSONL output.
        jsonl_path = os.path.join(output_dir, "detections.jsonl")

        with open(jsonl_path, encoding="utf-8") as file:
            json_rows = [
                json.loads(line)
                for line in file
            ]

        assert json_rows
        assert all(
            row["latitude"] is not None
            for row in json_rows
        )
        assert all(
            row["longitude"] is not None
            for row in json_rows
        )

        # 5. Verify SQLite detection records.
        db_rows = db.fetch_detections(summary["video_id"])

        assert db_rows
        assert all(
            row["latitude"] is not None
            for row in db_rows
        )
        assert all(
            row["longitude"] is not None
            for row in db_rows
        )

        # 6. Verify coordinates are within the GPS route.
        for row in db_rows:
            assert 26.9124 <= row["latitude"] <= 26.9134
            assert 75.7873 <= row["longitude"] <= 75.7883

        # 7. Verify all GPS points exist in SQLite.
        with closing(sqlite3.connect(db_path)) as conn:
            gps_count = conn.execute(
                "SELECT COUNT(*) FROM gps_points"
            ).fetchone()[0]

        assert gps_count == 2
