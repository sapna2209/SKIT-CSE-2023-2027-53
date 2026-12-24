"""
video_detection_fast.py

Batched YOLOv8 pothole detection with optional timestamp-based GPS matching.
When --gps and --recording-start are supplied, each detected frame is matched
to a GPS fix (or safely interpolated between nearby fixes). Coordinates are
stored in SQLite detections.latitude / detections.longitude. Unmatched fixes
are stored as SQL NULL rather than guessed.
"""
import argparse
import csv
import json
import os
import queue
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import cv2

# --------------------------------------------------
# 1. Paths and defaults
# --------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
DATABASE_DIR = os.path.join(PROJECT_ROOT, "database")

# Ensure imports work when this file is run directly from any working directory.
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, DATABASE_DIR)

from db_manager import DatabaseManager  # noqa: E402
from gps.gps_cleaning import clean_gps_points  # noqa: E402
from gps.gps_sync import interpolate_gps_with_status  # noqa: E402

MODEL_PATH = os.path.join(PROJECT_ROOT, "best.pt")
VIDEO_PATH = os.path.join(PROJECT_ROOT, "sample_video.mp4")
OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "output")

CONFIDENCE_THRESHOLD = 0.25
FRAME_INTERVAL = 30
BATCH_SIZE = 8
IMAGE_SIZE = 640
JPG_QUALITY = 85

FIELDS = [
    "video_id", "video_name", "frame_number", "video_time_sec",
    "x_min", "y_min", "x_max", "y_max", "bbox_area_ratio",
    "confidence", "frame_image_path", "latitude", "longitude",
    "gps_status",
]


# --------------------------------------------------
# 2. Background frame reader
# --------------------------------------------------
def read_frames(video_path, interval, out_q, batch_size, stats):
    """Decode every Nth frame in a background thread and send batches."""
    cap = cv2.VideoCapture(video_path)
    batch, idx = [], 0
    try:
        if not cap.isOpened():
            raise RuntimeError(f"Could not open video: {video_path}")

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
    except Exception as exc:
        stats["reader_error"] = str(exc)
    finally:
        stats["frames_read"] = idx
        if batch:
            out_q.put(batch)
        out_q.put(None)
        cap.release()


# --------------------------------------------------
# 3. Video processing + GPS matching
# --------------------------------------------------
def save_gps_points(
    db,
    video_id,
    gps_points,
    recording_start_time,
    duration,
):
    """Save GPS points using video-relative timestamps."""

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
    gps_edge_tolerance_seconds=1.0,
):
    """Run batched detection and save GPS-matched detections to SQLite."""
    if interval <= 0:
        raise ValueError("interval must be greater than zero")
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero")

    predict_kwargs = predict_kwargs or {}
    gps_points = gps_points or []

    if gps_points and recording_start_time is None:
        raise ValueError("recording_start_time is required when GPS points are supplied")
    if recording_start_time is not None and recording_start_time.tzinfo is None:
        raise ValueError("recording_start_time must include a timezone")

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
        print("Warning: could not read FPS; using 25.")

    duration = total_frames / fps if total_frames > 0 else 0.0
    video_name = os.path.basename(video_path)

    video_id = db.insert_video(
        filename=video_name,
        fps=fps,
        total_frames=total_frames,
        duration_sec=duration,
        recording_start=(
            recording_start_time.isoformat()
            if recording_start_time is not None else None
        ),
    )

    # Keep the original cleaned GPS track in gps_points as well as the
    # matched coordinates in detections.
    gps_timestamps = None
    if gps_points:
        gps_points = sorted(gps_points, key=lambda point: point.timestamp)
        gps_timestamps = [point.timestamp for point in gps_points]

    os.makedirs(out_dir, exist_ok=True)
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

    frame_queue = queue.Queue(maxsize=4)
    stats = {"frames_read": 0}
    reader = threading.Thread(
        target=read_frames,
        args=(video_path, interval, frame_queue, batch_size, stats),
        daemon=True,
    )
    reader.start()

    all_rows = []
    processed = 0
    gps_status_counts = Counter()
    t_wait = t_infer = t_images = t_db = 0.0
    start = time.perf_counter()

    try:
        while True:
            t = time.perf_counter()
            batch = frame_queue.get()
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
            for (frame_index, _frame), result in zip(batch, results):
                video_time_sec = frame_index / fps
                latitude = longitude = None
                gps_status = "no_data"

                if gps_points and recording_start_time is not None:
                    frame_datetime = (
                        recording_start_time.astimezone(timezone.utc)
                        + timedelta(seconds=video_time_sec)
                    )
                    location, gps_status = interpolate_gps_with_status(
                        gps_points,
                        frame_datetime,
                        max_gap_seconds=max_gps_gap_seconds,
                        edge_tolerance_seconds=gps_edge_tolerance_seconds,
                        timestamps=gps_timestamps,
                    )
                    if location is not None:
                        latitude = location["latitude"]
                        longitude = location["longitude"]

                gps_status_counts[gps_status] += 1

                boxes = result.boxes
                if boxes is None or len(boxes) == 0:
                    continue

                frame_height, frame_width = result.orig_shape
                t = time.perf_counter()
                annotated = result.plot()
                image_path = os.path.join(
                    frames_dir, f"frame_{frame_index:06d}.jpg"
                )
                cv2.imwrite(
                    image_path,
                    annotated,
                    [cv2.IMWRITE_JPEG_QUALITY, JPG_QUALITY],
                )
                if writer is not None:
                    writer.write(annotated)
                t_images += time.perf_counter() - t

                relative_image_path = os.path.relpath(
                    image_path, PROJECT_ROOT
                ).replace("\\", "/")

                for (x1, y1, x2, y2), confidence in zip(
                    boxes.xyxy.tolist(), boxes.conf.tolist()
                ):
                    if x2 <= x1 or y2 <= y1:
                        continue

                    area_ratio = (
                        (x2 - x1) * (y2 - y1)
                        / (frame_width * frame_height)
                    )
                    db_rows.append((
                        video_id,
                        frame_index,
                        round(video_time_sec, 3),
                        round(x1, 1),
                        round(y1, 1),
                        round(x2, 1),
                        round(y2, 1),
                        round(area_ratio, 5),
                        round(float(confidence), 4),
                        relative_image_path,
                        latitude,
                        longitude,
                    ))

                    all_rows.append({
                        "video_id": video_id,
                        "video_name": video_name,
                        "frame_number": frame_index,
                        "video_time_sec": round(video_time_sec, 3),
                        "x_min": round(x1, 1),
                        "y_min": round(y1, 1),
                        "x_max": round(x2, 1),
                        "y_max": round(y2, 1),
                        "bbox_area_ratio": round(area_ratio, 5),
                        "confidence": round(float(confidence), 4),
                        "frame_image_path": relative_image_path,
                        "latitude": latitude,
                        "longitude": longitude,
                        "gps_status": gps_status,
                    })

            t = time.perf_counter()
            db.insert_detections(db_rows)
            t_db += time.perf_counter() - t
    finally:
        if writer is not None:
            writer.release()
        reader.join(timeout=5)

    if stats.get("reader_error"):
        raise RuntimeError(f"Video frame reader failed: {stats['reader_error']}")

    elapsed = time.perf_counter() - start
    if duration <= 0:
        duration = stats["frames_read"] / fps
    
    gps_points_saved = save_gps_points(
        db,
        video_id,
        gps_points,
        recording_start_time,
        duration,
    )

    csv_path = os.path.join(out_dir, "detections.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as file:
        writer_csv = csv.DictWriter(file, fieldnames=FIELDS)
        writer_csv.writeheader()
        writer_csv.writerows(all_rows)

    jsonl_path = os.path.join(out_dir, "detections.jsonl")
    with open(jsonl_path, "w", encoding="utf-8") as file:
        for row in all_rows:
            file.write(json.dumps(row) + "\n")

    per_minute = elapsed / duration * 60 if duration else None
    matched_detections = sum(
        1 for row in all_rows
        if row["latitude"] is not None and row["longitude"] is not None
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
        "gps_points_saved": gps_points_saved,
        "gps_matched_detections": matched_detections,
        "gps_unmatched_detections": len(all_rows) - matched_detections,
        "gps_frame_status_counts": dict(gps_status_counts),
        "time_total_sec": round(elapsed, 2),
        "time_waiting_for_frames_sec": round(t_wait, 2),
        "time_inference_sec": round(t_infer, 2),
        "time_saving_images_sec": round(t_images, 2),
        "time_database_sec": round(t_db, 2),
        "seconds_per_video_minute": (
            round(per_minute, 1) if per_minute is not None else None
        ),
        "meets_FR006_(<=120s_per_video_minute)": bool(
            per_minute is not None and per_minute <= 120
        ),
    }

    with open(
        os.path.join(out_dir, "summary.json"), "w", encoding="utf-8"
    ) as file:
        json.dump(summary, file, indent=2)

    return summary


# --------------------------------------------------
# 4. Command-line entry point
# --------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Detect potholes in a video and optionally match GPS coordinates."
    )
    parser.add_argument("--video", default=VIDEO_PATH)
    parser.add_argument("--weights", default=MODEL_PATH)
    parser.add_argument("--gps", default=None, help="GPS file (.gpx, .nmea, .log, .txt)")
    parser.add_argument(
        "--recording-start",
        default=None,
        help='Video start timestamp, e.g. "2026-12-10T14:30:00+05:30"',
    )
    parser.add_argument("--max-gps-gap", type=float, default=5.0)
    parser.add_argument("--gps-edge-tolerance", type=float, default=1.0)
    parser.add_argument("--interval", type=int, default=FRAME_INTERVAL)
    parser.add_argument("--conf", type=float, default=CONFIDENCE_THRESHOLD)
    parser.add_argument("--batch", type=int, default=BATCH_SIZE)
    parser.add_argument("--imgsz", type=int, default=IMAGE_SIZE)
    parser.add_argument("--device", default=None, help="for example 0 for GPU, or cpu")
    parser.add_argument("--half", action="store_true", help="16-bit inference (GPU only)")
    parser.add_argument("--save-video", action="store_true")
    args = parser.parse_args()

    if args.interval <= 0 or args.batch <= 0:
        parser.error("--interval and --batch must be greater than zero")
    if args.max_gps_gap <= 0 or args.gps_edge_tolerance < 0:
        parser.error("--max-gps-gap must be positive and --gps-edge-tolerance non-negative")
    if bool(args.gps) != bool(args.recording_start):
        parser.error("provide both --gps and --recording-start, or neither")

    recording_start_time = None
    gps_points = None
    if args.gps:
        try:
            recording_start_time = datetime.fromisoformat(args.recording_start)
        except ValueError as exc:
            parser.error(f"invalid --recording-start timestamp: {exc}")
        if recording_start_time.tzinfo is None:
            parser.error("--recording-start must include a timezone offset")

        if not os.path.isfile(args.gps):
            parser.error(f"GPS file not found: {args.gps}")

        print("Loading GPS data...")
        try:
            from gps.gps_parser import parse_gps_file
        except ImportError as exc:
            parser.error(
                "GPS parsing dependencies are missing. Install them with: "
                "pip install gpxpy pynmea2"
            )
        raw_gps_points = parse_gps_file(args.gps)
        gps_points, cleaning_report = clean_gps_points(raw_gps_points)
        if not gps_points:
            parser.error("GPS file contains no usable timestamped coordinates")
        print(
            f"GPS points loaded: {len(gps_points)} "
            f"(dropped during cleaning: {cleaning_report.dropped_total})"
        )

    if not os.path.isfile(args.weights):
        parser.error(f"model not found: {args.weights}")
    if not os.path.isfile(args.video):
        parser.error(f"video not found: {args.video}")

    from ultralytics import YOLO

    print("Loading YOLO model...")
    model = YOLO(args.weights)
    predict_kwargs = {}
    if args.device is not None:
        predict_kwargs["device"] = args.device
    if args.half:
        predict_kwargs["half"] = True

    output_dir = os.path.join(
        OUTPUT_ROOT, os.path.splitext(os.path.basename(args.video))[0]
    )
    summary = process_video(
        args.video,
        model,
        DatabaseManager(),
        output_dir,
        interval=args.interval,
        conf=args.conf,
        batch_size=args.batch,
        imgsz=args.imgsz,
        save_video=args.save_video,
        predict_kwargs=predict_kwargs,
        gps_points=gps_points,
        recording_start_time=recording_start_time,
        max_gps_gap_seconds=args.max_gps_gap,
        gps_edge_tolerance_seconds=args.gps_edge_tolerance,
    )

    print("\n------------------------------------")
    print("VIDEO PROCESSING COMPLETED")
    print("------------------------------------")
    for key, value in summary.items():
        print(f"{key}: {value}")
    print("\nOutputs saved in:", output_dir)
    print("Database:", os.path.join(DATABASE_DIR, "potholes.db"))


if __name__ == "__main__":
    main()
