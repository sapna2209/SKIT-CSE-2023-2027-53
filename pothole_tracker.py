"""
pothole_tracker.py

Sprint 2 - Week 15
Turns per-frame detections into UNIQUE potholes.

The YOLO model detects the same pothole in many consecutive frames.
road_scoring.py needs one record per pothole, so detections whose boxes
overlap (IoU) in nearby frames are grouped into one track.

Each track becomes one pothole record:
    confidence       mean confidence of the track
    bbox_area_ratio  median box area ratio of the track
    video_time_sec   median video time of the track
    frames           number of frames the pothole was seen in
    segment_id       segment_id of the track (None if not assigned yet)
    detection_ids    ids of the detection rows merged into this pothole
"""
from statistics import mean, median

IOU_THRESHOLD = 0.2     # minimum box overlap to be the same pothole
MAX_FRAME_GAP = 3       # frames a pothole may disappear and still be the same
MIN_TRACK_FRAMES = 3    # tracks seen in fewer frames are treated as noise


def box_iou(a, b):
    """Intersection over union of two boxes (x_min, y_min, x_max, y_max)."""
    inter_w = min(a[2], b[2]) - max(a[0], b[0])
    inter_h = min(a[3], b[3]) - max(a[1], b[1])
    if inter_w <= 0 or inter_h <= 0:
        return 0.0
    inter = inter_w * inter_h
    union = ((a[2] - a[0]) * (a[3] - a[1])
             + (b[2] - b[0]) * (b[3] - b[1]) - inter)
    return inter / union if union > 0 else 0.0


def _box(row):
    return (row["x_min"], row["y_min"], row["x_max"], row["y_max"])


def group_into_tracks(detections, iou_threshold=IOU_THRESHOLD,
                      max_gap=MAX_FRAME_GAP):
    """Group per-frame detection rows (dicts) into tracks (lists of rows)."""
    tracks = []
    frames = {}
    for row in detections:
        frames.setdefault(row["frame_number"], []).append(row)

    for frame_number in sorted(frames):
        rows = frames[frame_number]
        pairs = []
        for t_index, track in enumerate(tracks):
            if frame_number - track["last_frame"] > max_gap:
                continue
            for r_index, row in enumerate(rows):
                score = box_iou(track["box"], _box(row))
                if score >= iou_threshold:
                    pairs.append((score, t_index, r_index))

        pairs.sort(reverse=True)
        used_tracks, used_rows = set(), set()
        for score, t_index, r_index in pairs:
            if t_index in used_tracks or r_index in used_rows:
                continue
            used_tracks.add(t_index)
            used_rows.add(r_index)
            track = tracks[t_index]
            track["rows"].append(rows[r_index])
            track["box"] = _box(rows[r_index])
            track["last_frame"] = frame_number

        for r_index, row in enumerate(rows):
            if r_index not in used_rows:
                tracks.append({"rows": [row], "box": _box(row),
                               "last_frame": frame_number})

    return [track["rows"] for track in tracks]


def find_unique_potholes(detections, iou_threshold=IOU_THRESHOLD,
                         max_gap=MAX_FRAME_GAP,
                         min_frames=MIN_TRACK_FRAMES):
    """Return one record per unique pothole, ordered by video time."""
    potholes = []
    for rows in group_into_tracks(detections, iou_threshold, max_gap):
        if len(rows) < min_frames:
            continue
        potholes.append({
            "confidence": mean(r["confidence"] for r in rows),
            "bbox_area_ratio": median(r["bbox_area_ratio"] for r in rows),
            "video_time_sec": median(r["video_time_sec"] for r in rows),
            "frames": len(rows),
            "segment_id": rows[len(rows) // 2].get("segment_id"),
            "detection_ids": [r["detection_id"] for r in rows
                              if "detection_id" in r],
        })
    potholes.sort(key=lambda p: p["video_time_sec"])
    return potholes
