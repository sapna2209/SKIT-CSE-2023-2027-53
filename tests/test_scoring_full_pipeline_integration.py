
import csv
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing

import cv2
import numpy as np

# Make the video-processing modules importable.
VIDEO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "video processing")
)

if VIDEO_DIR not in sys.path:
    sys.path.insert(0, VIDEO_DIR)

import video_detection_fast as vd
from road_scoring import calculate_road_score


class FakeBoxes:
    """Provides YOLO-like bounding boxes and confidence values."""

    def __init__(self, xyxy, conf):
        self.xyxy = np.array(xyxy, dtype=float).reshape(-1, 4)
        self.conf = np.array(conf, dtype=float)

    def __len__(self):
        return len(self.conf)


class FakeResult:
    """Provides the properties used by the detection pipeline."""

    def __init__(self, frame, boxes):
        self.boxes = boxes
        self.orig_shape = frame.shape[:2]
        self.frame = frame

    def plot(self):
        return self.frame.copy()


class FakeModel:
    """Returns four distinct boxes in the first processed frame."""

    def predict(self, frames, **kwargs):
        results = []

        for frame in frames:
            boxes = FakeBoxes(
                [
                    [10, 10, 74, 34],       # Area ratio: 0.005
                    [100, 50, 164, 98],     # Area ratio: 0.010
                    [200, 100, 296, 148],   # Area ratio: 0.015
                    [400, 200, 528, 248],   # Area ratio: 0.020
                ],
                [0.90, 0.80, 0.70, 0.20]
            )

            results.append(FakeResult(frame, boxes))

        return results


def test_scoring_on_full_pipeline_output():
    with tempfile.TemporaryDirectory() as tmp:

        video_path = os.path.join(tmp, "scoring_test.mp4")
        db_path = os.path.join(tmp, "test.db")
        output_dir = os.path.join(tmp, "output")

        # 1. Create a short synthetic video.
        video_writer = cv2.VideoWriter(
            video_path,
            cv2.VideoWriter_fourcc(*"mp4v"),
            10,
            (640, 480)
        )

        assert video_writer.isOpened(), "Could not create test video"

        try:
            for _ in range(2):
                frame = np.full(
                    (480, 640, 3),
                    90,
                    dtype=np.uint8
                )
                video_writer.write(frame)
        finally:
            video_writer.release()

        # 2. Initialize the actual project database schema.
        schema_path = os.path.abspath(
            os.path.join("database", "schema.sql")
        )

        assert os.path.exists(schema_path), "Database schema not found"

        with closing(sqlite3.connect(db_path)) as conn:
            with open(schema_path, encoding="utf-8") as schema:
                conn.executescript(schema.read())
            conn.commit()

        db = vd.DatabaseManager(db_path)

        # 3. Run the actual video detection pipeline.
        summary = vd.process_video(
            video_path=video_path,
            model=FakeModel(),
            db=db,
            out_dir=output_dir,
            interval=30,
            conf=0.15,
            batch_size=4
        )

        assert summary["detections_saved"] == 4

        # 4. Read the actual detections saved by the pipeline.
        db_rows = db.fetch_detections(summary["video_id"])

        assert len(db_rows) == 4

        # Confirm the pipeline stored valid confidence and area values.
        expected_areas = [0.005, 0.010, 0.015, 0.020]

        for row, expected_area in zip(db_rows, expected_areas):
            assert row["bbox_area_ratio"] is not None
            assert abs(row["bbox_area_ratio"] - expected_area) < 1e-5

        # 5. Pass actual database detection records to the scorer.
        scoring_input = [
            {
                "confidence": row["confidence"],
                "bbox_area_ratio": row["bbox_area_ratio"]
            }
            for row in db_rows
        ]

        result = calculate_road_score(scoring_input)

        # Three detections meet the scoring threshold of 0.25.
        assert result["pothole_count"] == 3
        assert result["count_severity"] == 24.00
        assert result["size_severity"] == 47.92
        assert result["road_score"] == 35.96
        assert result["road_condition"] == "Good"

        # 6. Verify CSV output matches the database detections.
        csv_path = os.path.join(output_dir, "detections.csv")

        with open(
            csv_path,
            newline="",
            encoding="utf-8"
        ) as file:
            csv_rows = list(csv.DictReader(file))

        assert len(csv_rows) == 4

        for row in csv_rows:
            assert row["confidence"] != ""
            assert row["bbox_area_ratio"] != ""

        # 7. Verify JSONL output matches the database detections.
        jsonl_path = os.path.join(output_dir, "detections.jsonl")

        with open(jsonl_path, encoding="utf-8") as file:
            json_rows = [
                json.loads(line)
                for line in file
            ]

        assert len(json_rows) == 4

        # 8. Verify the same scoring result can be calculated
        # from the structured JSONL pipeline output.
        json_scoring_input = [
            {
                "confidence": row["confidence"],
                "bbox_area_ratio": row["bbox_area_ratio"]
            }
            for row in json_rows
        ]

        json_result = calculate_road_score(json_scoring_input)

        assert json_result == result
