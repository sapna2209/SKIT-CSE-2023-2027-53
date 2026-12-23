
"""
Fast pothole detection with GPS synchronization.

- Samples video frames at a fixed interval.
- Runs YOLO inference in batches.
- Stores detections in SQLite, CSV and JSONL.
- Parses GPS coordinates from an Excel file.
- Matches sampled frames with GPS coordinates using interpolation.
- Saves GPS points and GPS match statistics.
"""

import argparse
import csv
import json
import os
import queue
import sys
import threading
import time
from datetime import timedelta, timezone
from bisect import bisect_left

import cv2

# --------------------------------------------------
# 1. Paths and default settings
# --------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
DATABASE_DIR = os.path.join(PROJECT_ROOT, "database")

sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, DATABASE_DIR)

from db_manager import DatabaseManager  # noqa: E402
from gps.gps_sync import interpolate_gps  # noqa: E402
from gps.gps_parser import parse_excel_gps  # noqa: E402

MODEL_PATH = os.path.join(PROJECT_ROOT, "best.pt")
VIDEO_PATH = os.path.join(PROJECT_ROOT, "sample_video.mp4")
OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "output")

CONFIDENCE_THRESHOLD = 0.25
FRAME_INTERVAL = 30
BATCH_SIZE = 8
IMAGE_SIZE = 640
JPG_QUALITY = 85

FIELDS = [
    "video_id",
    "video_name",
    "frame_number",
    "video_time_sec",
    "x_min",
    "y_min",
    "x_max",
    "y_max",
    "bbox_area_ratio",
    "confidence",
    "frame_image_path",
    "latitude",
    "longitude",
]


# --------------------------------------------------
# 2. GPS helpers
# --------------------------------------------------

def prepare_gps_points(gps_points):
    """Validate, normalize and sort GPSPoint objects."""

    if not gps_points:
        return []

    prepared = []

    for point in gps_points:
        timestamp = point.timestamp

        if timestamp.tzinfo is None:
            raise ValueError(
                "Every GPS timestamp must be timezone-aware."
            )

        timestamp = timestamp.astimezone(timezone.utc)

        prepared.append(
            (
                timestamp,
                point.latitude,
                point.longitude,
            )
        )

    prepared.sort(key=lambda item: item[0])

    # Create normalized GPSPoint-like objects without modifying
    # the original GPSPoint instances.
    normalized = []

    for point, item in zip(
        sorted(gps_points, key=lambda p: p.timestamp),
        prepared,
    ):
        normalized.append(
            type(point)(
                timestamp=item[0],
                latitude=item[1],
                longitude=item[2],
                altitude=getattr(point, "altitude", None),
                speed_mps=getattr(point, "speed_mps", None),
                accuracy_m=getattr(point, "accuracy_m", None),
            )
        )

    return normalized


def match_frame_gps(
    gps_points,
    frame_time,
    max_gap_seconds=5.0,
    edge_tolerance_seconds=0.0,
):
    """
    Match a frame timestamp to GPS coordinates.

    Uses interpolation between surrounding GPS points.
    Outside the GPS range, a nearest edge point is accepted
    only when it is within edge_tolerance_seconds.
    """

    if not gps_points:
        return None

    location = interpolate_gps(
        gps_points,
        frame_time,
        max_gap_seconds=max_gap_seconds,
    )

    if location is not None:
        return location

    if edge_tolerance_seconds <= 0:
        return None

    timestamps = [point.timestamp for point in gps_points]
    index = bisect_left(timestamps, frame_time)

    if index == 0:
        nearest = gps_points[0]
        difference = abs(
            (frame_time - nearest.timestamp).total_seconds()
        )

    elif index == len(gps_points):
        nearest = gps_points[-1]
        difference = abs(
            (frame_time - nearest.timestamp).total_seconds()
        )

    else:
        return None

    if difference > edge_tolerance_seconds:
        return None

    return {
        "latitude": round(nearest.latitude, 7),
        "longitude": round(nearest.longitude, 7),
    }


def save_gps_points(
    db,
    video_id,
    gps_points,
    recording_start_time,
    duration,
):
    """Save GPS points as video-relative timestamps."""

    if not gps_points:
        return 0

    rows = []

    for point in gps_points:
        video_time = (
            point.timestamp - recording_start_time
        ).total_seconds()

        if 0 <= video_time <= duration:
            rows.append({
                "video_time_sec": round(video_time, 3),
                "latitude": point.latitude,
                "longitude": point.longitude,
            })

    if not rows:
        return 0

    return db.insert_gps_points(
        video_id,
        rows,
        replace_existing=True,
    )


# --------------------------------------------------
# 3. Background frame reader
# --------------------------------------------------

def read_frames(video_path, interval, out_q, batch_size, stats):
    """Decode video frames in a background thread."""

    cap = cv2.VideoCapture(video_path)
    batch = []
    idx = 0

    try:
        while True:
            if idx % interval == 0:
                ok, frame = cap.read()

                if not ok:
                    break

                batch.append((idx, frame))

                if len(batch) == batch_size:
                    out_q.put(batch)
                    batch = []

            elif not cap.grab():
                break

            idx += 1

    finally:
        stats["frames_read"] = idx

        if batch:
            out_q.put(batch)

        out_q.put(None)
        cap.release()


# --------------------------------------------------
# 4. Main processing
# --------------------------------------------------

def process_video(
    video_path,
    model,
    db,
    out_dir,
    interval=FRAME_INTERVAL,
    conf=CONFIDENCE_THRESHOLD,
    batch_size=BATCH_SIZE,
    imgsz=IMAGE_SIZE,
    save_video=False,
    predict_kwargs=None,
    gps_points=None,
    recording_start_time=None,
    max_gps_gap_seconds=5.0,
    gps_edge_tolerance_seconds=0.0,
    time_offset_seconds=0.0,
):
    """
    Process a video and optionally synchronize detections with GPS.

    GPS timestamps and recording_start_time must be timezone-aware.
    """

    if interval <= 0:
        raise ValueError("interval must be greater than zero.")

    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero.")

    if max_gps_gap_seconds <= 0:
        raise ValueError(
            "max_gps_gap_seconds must be greater than zero."
        )

    if gps_edge_tolerance_seconds < 0:
        raise ValueError(
            "gps_edge_tolerance_seconds cannot be negative."
        )

    predict_kwargs = predict_kwargs or {}
    gps_points = prepare_gps_points(gps_points)

    gps_enabled = bool(gps_points)

    if gps_enabled and recording_start_time is None:
        raise ValueError(
            "recording_start_time is required when GPS points are supplied."
        )

    if recording_start_time is not None:
        if recording_start_time.tzinfo is None:
            raise ValueError(
                "recording_start_time must be timezone-aware."
            )

        recording_start_time = recording_start_time.astimezone(
            timezone.utc
        )

    os.makedirs(out_dir, exist_ok=True)

    cap = cv2.VideoCapture(video_path)

    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    cap.release()

    if fps <= 0:
        fps = 25.0
        print("Warning: could not read FPS, using 25.")

    duration = total_frames / fps if total_frames > 0 else 0.0

    video_name = os.path.basename(video_path)

    video_id = db.insert_video(
        filename=video_name,
        fps=fps,
        total_frames=total_frames,
        duration_sec=duration,
        recording_start=recording_start_time,
    )

    frames_dir = os.path.join(out_dir, "frames")
    os.makedirs(frames_dir, exist_ok=True)

    writer = None

    if save_video:
        writer = cv2.VideoWriter(
            os.path.join(out_dir, "annotated.mp4"),
            cv2.VideoWriter_fourcc(*"mp4v"),
            max(1.0, fps / interval),
            (width, height),
        )

    q = queue.Queue(maxsize=4)
    stats = {"frames_read": 0}

    reader = threading.Thread(
        target=read_frames,
        args=(video_path, interval, q, batch_size, stats),
        daemon=True,
    )
    reader.start()

    all_rows = []
    processed = 0

    gps_matched_detections = 0
    gps_unmatched_detections = 0

    t_wait = 0.0
    t_infer = 0.0
    t_images = 0.0
    t_db = 0.0

    start = time.perf_counter()

    try:
        while True:
            t = time.perf_counter()
            batch = q.get()
            t_wait += time.perf_counter() - t

            if batch is None:
                break

            t = time.perf_counter()

            results = model.predict(
                [frame for _, frame in batch],
                imgsz=imgsz,
                conf=conf,
                iou=0.45,
                verbose=False,
                **predict_kwargs,
            )

            t_infer += time.perf_counter() - t
            processed += len(batch)

            db_rows = []

            for (idx, frame), res in zip(batch, results):
                boxes = res.boxes

                if boxes is None or len(boxes) == 0:
                    continue

                h, w = res.orig_shape

                t = time.perf_counter()

                annotated = res.plot()

                img_file = os.path.join(
                    frames_dir,
                    f"frame_{idx:06d}.jpg",
                )

                cv2.imwrite(
                    img_file,
                    annotated,
                    [cv2.IMWRITE_JPEG_QUALITY, JPG_QUALITY],
                )

                if writer is not None:
                    writer.write(annotated)

                t_images += time.perf_counter() - t

                rel_path = os.path.relpath(
                    img_file,
                    PROJECT_ROOT,
                ).replace("\\", "/")

                frame_video_time = idx / fps

                latitude = None
                longitude = None

                if gps_enabled:
                    frame_time = (
                        recording_start_time
                        + timedelta(
                            seconds=(
                                frame_video_time
                                + time_offset_seconds
                            )
                        )
                    )

                    location = match_frame_gps(
                        gps_points,
                        frame_time,
                        max_gps_gap_seconds,
                        gps_edge_tolerance_seconds,
                    )

                    if location is not None:
                        latitude = location["latitude"]
                        longitude = location["longitude"]

                for (x1, y1, x2, y2), confidence in zip(
                    boxes.xyxy.tolist(),
                    boxes.conf.tolist(),
                ):
                    if x2 <= x1 or y2 <= y1:
                        continue

                    ratio = (
                        (x2 - x1) * (y2 - y1)
                    ) / (w * h)

                    row = (
                        video_id,
                        idx,
                        round(frame_video_time, 3),
                        round(x1, 1),
                        round(y1, 1),
                        round(x2, 1),
                        round(y2, 1),
                        round(ratio, 5),
                        round(float(confidence), 4),
                        rel_path,
                        latitude,
                        longitude,
                    )

                    db_rows.append(row)

                    if latitude is not None and longitude is not None:
                        gps_matched_detections += 1
                    else:
                        gps_unmatched_detections += 1

                    csv_row = (
                        row[0],
                        video_name,
                    ) + row[1:]

                    all_rows.append(dict(zip(FIELDS, csv_row)))

            t = time.perf_counter()

            if db_rows:
                db.insert_detections(db_rows)

            t_db += time.perf_counter() - t

    finally:
        if writer is not None:
            writer.release()

        reader.join()

    elapsed = time.perf_counter() - start

    if duration <= 0:
        duration = stats["frames_read"] / fps

    gps_points_saved = 0

    if gps_enabled:
        gps_points_saved = save_gps_points(
            db,
            video_id,
            gps_points,
            recording_start_time,
            duration,
        )

    # --------------------------------------------------
    # 5. Export detections
    # --------------------------------------------------

    csv_path = os.path.join(out_dir, "detections.csv")

    with open(
        csv_path,
        "w",
        newline="",
        encoding="utf-8",
    ) as f:
        wr = csv.DictWriter(f, fieldnames=FIELDS)
        wr.writeheader()
        wr.writerows(all_rows)

    jsonl_path = os.path.join(out_dir, "detections.jsonl")

    with open(jsonl_path, "w", encoding="utf-8") as f:
        for row in all_rows:
            f.write(json.dumps(row) + "\n")

    # --------------------------------------------------
    # 6. Summary
    # --------------------------------------------------

    per_min = elapsed / duration * 60 if duration else None

    gps_match_rate = (
        gps_matched_detections / len(all_rows) * 100
        if all_rows
        else 0.0
    )

    summary = {
        "video": video_name,
        "video_id": video_id,
        "video_duration_sec": round(duration, 2),
        "fps": round(fps, 2),
        "frame_interval": interval,
        "batch_size": batch_size,
        "imgsz": imgsz,
        "confidence_threshold": conf,
        "frames_in_video": stats["frames_read"],
        "frames_processed": processed,
        "detections_saved": len(all_rows),
        "gps_enabled": gps_enabled,
        "gps_points_saved": gps_points_saved,
        "gps_matched_detections": gps_matched_detections,
        "gps_unmatched_detections": gps_unmatched_detections,
        "gps_match_rate_percent": round(gps_match_rate, 2),
        "time_total_sec": round(elapsed, 2),
        "time_waiting_for_frames_sec": round(t_wait, 2),
        "time_inference_sec": round(t_infer, 2),
        "time_saving_images_sec": round(t_images, 2),
        "time_database_sec": round(t_db, 2),
        "seconds_per_video_minute": (
            round(per_min, 1) if per_min is not None else None
        ),
        "meets_FR006_(<=120s_per_video_minute)": bool(
            per_min is not None and per_min <= 120
        ),
    }

    with open(
        os.path.join(out_dir, "summary.json"),
        "w",
        encoding="utf-8",
    ) as f:
        json.dump(summary, f, indent=2)

    return summary


# --------------------------------------------------
# 7. Command-line entry point
# --------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Detect potholes in a video and synchronize GPS."
    )

    ap.add_argument("--video", default=VIDEO_PATH)
    ap.add_argument(
        "--gps",
        required=True,
        help="Path to the GPS Excel file (.xlsx)",
    )
    ap.add_argument("--weights", default=MODEL_PATH)
    ap.add_argument("--interval", type=int, default=FRAME_INTERVAL)
    ap.add_argument("--conf", type=float, default=CONFIDENCE_THRESHOLD)
    ap.add_argument("--batch", type=int, default=BATCH_SIZE)
    ap.add_argument("--imgsz", type=int, default=IMAGE_SIZE)
    ap.add_argument("--device", default=None)
    ap.add_argument("--half", action="store_true")
    ap.add_argument("--save-video", action="store_true")

    a = ap.parse_args()

    if not os.path.exists(a.weights):
        print("Error: model not found:", a.weights)
        return

    if not os.path.exists(a.video):
        print("Error: video not found:", a.video)
        return

    if not os.path.exists(a.gps):
        print("Error: GPS file not found:", a.gps)
        return

    try:
        gps_points = parse_excel_gps(a.gps)

        if not gps_points:
            print("Error: No valid GPS records found.")
            return

        # Video and GPS are recorded simultaneously.
        # The first GPS timestamp is used as the recording start.
        recording_start_time = gps_points[0].timestamp

    except (ValueError, FileNotFoundError) as exc:
        print("GPS parsing error:", exc)
        return

    from ultralytics import YOLO

    print("Loading YOLO model...")
    model = YOLO(a.weights)

    kwargs = {}

    if a.device is not None:
        kwargs["device"] = a.device

    if a.half:
        kwargs["half"] = True

    out_dir = os.path.join(
        OUTPUT_ROOT,
        os.path.splitext(os.path.basename(a.video))[0],
    )

    summary = process_video(
        video_path=a.video,
        model=model,
        db=DatabaseManager(),
        out_dir=out_dir,
        interval=a.interval,
        conf=a.conf,
        batch_size=a.batch,
        imgsz=a.imgsz,
        save_video=a.save_video,
        predict_kwargs=kwargs,
        gps_points=gps_points,
        recording_start_time=recording_start_time,
        max_gps_gap_seconds=15,
        gps_edge_tolerance_seconds=0,
    )

    print("\n------------------------------------")
    print("VIDEO PROCESSING COMPLETED")
    print("------------------------------------")

    for key, value in summary.items():
        print(f"{key}: {value}")

    print("\nOutputs saved in:", out_dir)
    print("Database:", os.path.join(DATABASE_DIR, "potholes.db"))


if __name__ == "__main__":
    main()
