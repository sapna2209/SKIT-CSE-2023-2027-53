import os
import sqlite3
from contextlib import contextmanager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(BASE_DIR, "potholes.db")


def _to_list(x):
    """Works for YOLO tensors (.tolist) and plain Python lists."""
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

    # ---------- videos ----------
    def insert_video(self, filename, fps=None, total_frames=None,
                     duration_sec=None, recording_start=None):
        """Save one uploaded video and return its video_id."""
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO videos
                   (filename, fps, total_frames, duration_sec, recording_start)
                   VALUES (?, ?, ?, ?, ?)""",
                (filename, fps, total_frames, duration_sec, recording_start))
            return cur.lastrowid

    # ---------- detections ----------
    def insert_detection(self, video_id, frame_number, video_time_sec, bbox,
                         confidence, bbox_area_ratio=None, frame_image_path=None,
                         latitude=None, longitude=None):
        """Save one detection, including optional matched GPS coordinates."""
        row = self._make_row(
            video_id, frame_number, video_time_sec, bbox,
            confidence, bbox_area_ratio, frame_image_path,
            latitude=latitude, longitude=longitude
        )
        return self.insert_detections([row])

    def insert_detections(self, rows):
        """Save many detections in one transaction (fast).

        Accepts legacy 10-field rows or GPS-aware 12-field rows.
        """
        if not rows:
            return 0

        normalized_rows = []
        for row in rows:
            row = tuple(row)
            if len(row) == 10:
                row = row + (None, None)
            elif len(row) != 12:
                raise ValueError(
                    f"Each detection row must contain 10 or 12 values; got {len(row)}"
                )
            latitude, longitude = row[-2], row[-1]
            if (latitude is None) != (longitude is None):
                raise ValueError("latitude and longitude must both be set or both be None")
            if latitude is not None:
                latitude, longitude = float(latitude), float(longitude)
                if not -90 <= latitude <= 90:
                    raise ValueError(f"Invalid latitude: {latitude}")
                if not -180 <= longitude <= 180:
                    raise ValueError(f"Invalid longitude: {longitude}")
            normalized_rows.append(row[:-2] + (latitude, longitude))

        with self._connect() as conn:
            conn.executemany(
                """INSERT INTO detections
                   (video_id, frame_number, video_time_sec,
                    x_min, y_min, x_max, y_max,
                    bbox_area_ratio, confidence, frame_image_path,
                    latitude, longitude)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                normalized_rows
            )
        return len(normalized_rows)

    def insert_gps_points(self, video_id, gps_points, recording_start_time):
        """Persist cleaned GPS fixes as video-relative seconds in gps_points."""
        if not gps_points:
            return 0
        if recording_start_time is None or recording_start_time.tzinfo is None:
            raise ValueError("recording_start_time must be timezone-aware")

        from datetime import timezone

        start_utc = recording_start_time.astimezone(timezone.utc)
        rows = []
        for point in gps_points:
            timestamp = point.timestamp
            if timestamp.tzinfo is None:
                raise ValueError("GPS point timestamps must be timezone-aware")
            seconds = (timestamp.astimezone(timezone.utc) - start_utc).total_seconds()
            rows.append((
                int(video_id),
                float(seconds),
                float(point.latitude),
                float(point.longitude)
            ))

        with self._connect() as conn:
            conn.executemany(
                """INSERT INTO gps_points
                   (video_id, video_time_sec, latitude, longitude)
                   VALUES (?, ?, ?, ?)""",
                rows
            )
        return len(rows)

    def insert_from_yolo_result(self, video_id, frame_number, fps, result,
                                frame_image_path=None, min_conf=0.0,
                                latitude=None, longitude=None):
        """Save every box of one YOLOv8 result (one frame). Returns count saved.

        result = model(frame)[0]   # Ultralytics Results object
        """
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return 0
        height, width = result.orig_shape
        video_time = frame_number / fps if fps else 0.0

        rows = []
        for (x1, y1, x2, y2), conf in zip(_to_list(boxes.xyxy), _to_list(boxes.conf)):
            if conf < min_conf:
                continue
            area_ratio = (max(0, x2 - x1) * max(0, y2 - y1)) / (width * height)
            rows.append(self._make_row(video_id, frame_number, video_time,
                                       (x1, y1, x2, y2), conf,
                                       area_ratio, frame_image_path,
                                       latitude=latitude, longitude=longitude))
        return self.insert_detections(rows)

    @staticmethod
    def _make_row(video_id, frame_number, video_time_sec, bbox,
                  confidence, bbox_area_ratio, frame_image_path,
                  latitude=None, longitude=None):
        x1, y1, x2, y2 = bbox
        if not 0.0 <= float(confidence) <= 1.0:
            raise ValueError(f"confidence must be between 0 and 1, got {confidence}")
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"invalid bounding box: {bbox}")
        if (latitude is None) != (longitude is None):
            raise ValueError("latitude and longitude must both be set or both be None")
        if latitude is not None:
            latitude, longitude = float(latitude), float(longitude)
            if not -90 <= latitude <= 90:
                raise ValueError(f"Invalid latitude: {latitude}")
            if not -180 <= longitude <= 180:
                raise ValueError(f"Invalid longitude: {longitude}")
        return (video_id, int(frame_number), float(video_time_sec),
                float(x1), float(y1), float(x2), float(y2),
                None if bbox_area_ratio is None else float(bbox_area_ratio),
                float(confidence), frame_image_path,
                None if latitude is None else float(latitude),
                None if longitude is None else float(longitude))

    # ---------- reading back ----------
    def fetch_detections(self, video_id):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detections WHERE video_id = ? ORDER BY video_time_sec",
                (video_id,)).fetchall()
        return [dict(r) for r in rows]

    def count_detections(self, video_id):
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM detections WHERE video_id = ?",
                (video_id,)).fetchone()[0]