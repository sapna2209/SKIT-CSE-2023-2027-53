
import os
import math
import sqlite3
from contextlib import contextmanager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(BASE_DIR, "potholes.db")


def _to_list(x):
    """Works with YOLO tensors and plain Python lists."""
    return x.tolist() if hasattr(x, "tolist") else list(x)


class DatabaseManager:
    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = db_path

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")

        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _validate_coordinates(latitude, longitude):
        """Validate an optional GPS coordinate pair."""

        if latitude is None and longitude is None:
            return None, None

        if latitude is None or longitude is None:
            raise ValueError(
                "Latitude and longitude must both be supplied"
            )

        latitude = float(latitude)
        longitude = float(longitude)

        if not math.isfinite(latitude) or not math.isfinite(longitude):
            raise ValueError("GPS coordinates must be finite numbers")

        if not -90 <= latitude <= 90:
            raise ValueError("Invalid latitude")

        if not -180 <= longitude <= 180:
            raise ValueError("Invalid longitude")

        return latitude, longitude

    # ---------- videos ----------

    def insert_video(
        self,
        filename,
        fps=None,
        total_frames=None,
        duration_sec=None,
        recording_start=None
    ):
        """Save one uploaded video and return its video_id."""

        if hasattr(recording_start, "isoformat"):
            recording_start = recording_start.isoformat()

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO videos
                (filename, fps, total_frames, duration_sec, recording_start)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    filename,
                    fps,
                    total_frames,
                    duration_sec,
                    recording_start
                )
            )

            return cur.lastrowid

    # ---------- detections ----------

    def insert_detection(
        self,
        video_id,
        frame_number,
        video_time_sec,
        bbox,
        confidence,
        bbox_area_ratio=None,
        frame_image_path=None,
        latitude=None,
        longitude=None
    ):
        """Save one detection with optional GPS coordinates."""

        row = self._make_row(
            video_id,
            frame_number,
            video_time_sec,
            bbox,
            confidence,
            bbox_area_ratio,
            frame_image_path,
            latitude,
            longitude
        )

        return self.insert_detections([row])

    def insert_detections(self, rows):
        """
        Save multiple detections in one transaction.

        Supports legacy 10-value rows and GPS-enabled 12-value rows.
        """

        if not rows:
            return 0

        normalized_rows = []

        for row in rows:
            row = tuple(row)

            if len(row) == 10:
                # Existing callers without GPS coordinates.
                row = row + (None, None)

            elif len(row) != 12:
                raise ValueError(
                    "Detection rows must contain 10 or 12 values"
                )

            latitude, longitude = self._validate_coordinates(
                row[10],
                row[11]
            )

            normalized_rows.append(
                row[:10] + (latitude, longitude)
            )

        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO detections
                (
                    video_id,
                    frame_number,
                    video_time_sec,
                    x_min,
                    y_min,
                    x_max,
                    y_max,
                    bbox_area_ratio,
                    confidence,
                    frame_image_path,
                    latitude,
                    longitude
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                normalized_rows
            )

        return len(normalized_rows)

    def insert_from_yolo_result(
        self,
        video_id,
        frame_number,
        fps,
        result,
        frame_image_path=None,
        min_conf=0.0
    ):
        """Save every box from one YOLOv8 result."""

        boxes = result.boxes

        if boxes is None or len(boxes) == 0:
            return 0

        height, width = result.orig_shape
        video_time = frame_number / fps if fps else 0.0

        rows = []

        for (x1, y1, x2, y2), conf in zip(
            _to_list(boxes.xyxy),
            _to_list(boxes.conf)
        ):
            if conf < min_conf:
                continue

            area_ratio = (
                max(0, x2 - x1) * max(0, y2 - y1)
            ) / (width * height)

            rows.append(
                self._make_row(
                    video_id,
                    frame_number,
                    video_time,
                    (x1, y1, x2, y2),
                    conf,
                    area_ratio,
                    frame_image_path
                )
            )

        return self.insert_detections(rows)

    @staticmethod
    def _make_row(
        video_id,
        frame_number,
        video_time_sec,
        bbox,
        confidence,
        bbox_area_ratio,
        frame_image_path,
        latitude=None,
        longitude=None
    ):
        """Build and validate a detection database row."""

        x1, y1, x2, y2 = bbox

        confidence = float(confidence)

        if not 0.0 <= confidence <= 1.0:
            raise ValueError(
                f"confidence must be between 0 and 1, got {confidence}"
            )

        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid bounding box: {bbox}")

        latitude, longitude = DatabaseManager._validate_coordinates(
            latitude,
            longitude
        )

        row = (
            video_id,
            int(frame_number),
            float(video_time_sec),
            float(x1),
            float(y1),
            float(x2),
            float(y2),
            (
                None if bbox_area_ratio is None
                else float(bbox_area_ratio)
            ),
            confidence,
            frame_image_path
        )

        # Preserve the old 10-value format when GPS is absent.
        if latitude is None:
            return row

        return row + (latitude, longitude)

    # ---------- GPS points ----------

    def insert_gps_points(
        self,
        video_id,
        points,
        replace_existing=True
    ):
        """
        Save GPS points for one video in a single transaction.

        Accepted input:
            Iterable of dictionaries with:
                video_time_sec, latitude, longitude

            Or iterable of 3-value tuples:
                (video_time_sec, latitude, longitude)

            A pandas DataFrame is also accepted.

        By default, existing GPS points for this video are
        replaced to avoid duplicate records on reprocessing.

        Returns:
            Number of GPS records saved.
        """

        if hasattr(points, "to_dict"):
            points = points.to_dict("records")

        rows = []

        for point in points:
            if isinstance(point, dict):
                video_time_sec = point["video_time_sec"]
                latitude = point["latitude"]
                longitude = point["longitude"]
            else:
                video_time_sec, latitude, longitude = point

            video_time_sec = float(video_time_sec)

            if not math.isfinite(video_time_sec) or video_time_sec < 0:
                raise ValueError(
                    "GPS video_time_sec must be a finite non-negative number"
                )

            latitude, longitude = self._validate_coordinates(
                latitude,
                longitude
            )

            rows.append(
                (
                    video_id,
                    video_time_sec,
                    latitude,
                    longitude
                )
            )

        with self._connect() as conn:
            if replace_existing:
                conn.execute(
                    "DELETE FROM gps_points WHERE video_id = ?",
                    (video_id,)
                )

            if rows:
                conn.executemany(
                    """
                    INSERT INTO gps_points
                    (video_id, video_time_sec, latitude, longitude)
                    VALUES (?, ?, ?, ?)
                    """,
                    rows
                )

        return len(rows)

    def fetch_gps_points(self, video_id):
        """Retrieve GPS points for a video in chronological order."""

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT gps_id, video_id, video_time_sec,
                       latitude, longitude
                FROM gps_points
                WHERE video_id = ?
                ORDER BY video_time_sec, gps_id
                """,
                (video_id,)
            ).fetchall()

        return [dict(row) for row in rows]

    # ---------- reading detections ----------

    def fetch_detections(self, video_id):
        """Retrieve detections for a video."""

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM detections
                WHERE video_id = ?
                ORDER BY video_time_sec
                """,
                (video_id,)
            ).fetchall()

        return [dict(row) for row in rows]

    def count_detections(self, video_id):
        """Return the number of detections for a video."""

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT COUNT(*)
                FROM detections
                WHERE video_id = ?
                """,
                (video_id,)
            ).fetchone()[0]
