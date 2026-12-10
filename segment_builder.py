"""
segment_builder.py

Sprint 2 - Week 16
Road-segment definition logic using GPS clustering.

GPS points are clustered along the driven path: consecutive points are
grouped into one road segment until the path length reaches
SEGMENT_LENGTH_M. A new segment also starts after a long GPS gap.
Each segment stores its start/end position and its time range, so
detections can be assigned to it by video time.

Usage:
    python segment_builder.py                  (video 1, print only)
    python segment_builder.py --video 1 --save (write road_segments and
                                                detections.segment_id)
"""
import argparse
import math
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "potholes.db")

SEGMENT_LENGTH_M = 25.0   # path length of one road segment (matches the Week 14 tuning)
MAX_GAP_SEC = 5.0         # a longer GPS gap starts a new segment
MIN_STEP_M = 1.0          # smaller moves are GPS jitter and are ignored
MIN_SEGMENT_M = 10.0      # a shorter last piece is merged into the previous one

EARTH_RADIUS_M = 6371000.0


def haversine_m(lat1, lon1, lat2, lon2):
    """Distance in metres between two latitude/longitude points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_lat = p2 - p1
    d_lon = math.radians(lon2 - lon1)
    a = (math.sin(d_lat / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(d_lon / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def clean_points(points):
    """Keep valid points, sorted by time. Each point: video_time_sec, latitude, longitude."""
    valid = []
    for p in points:
        lat, lon = float(p["latitude"]), float(p["longitude"])
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            valid.append({"video_time_sec": float(p["video_time_sec"]),
                          "latitude": lat, "longitude": lon})
    valid.sort(key=lambda p: p["video_time_sec"])
    return valid


def _new_segment(point):
    return {"start_lat": point["latitude"], "start_lon": point["longitude"],
            "end_lat": point["latitude"], "end_lon": point["longitude"],
            "start_time": point["video_time_sec"], "end_time": point["video_time_sec"],
            "length_m": 0.0, "points": 1}


def _extend(segment, point, step_m):
    segment["end_lat"] = point["latitude"]
    segment["end_lon"] = point["longitude"]
    segment["end_time"] = point["video_time_sec"]
    segment["length_m"] += step_m
    segment["points"] += 1


def build_segments(points, segment_length_m=SEGMENT_LENGTH_M,
                   max_gap_sec=MAX_GAP_SEC, min_step_m=MIN_STEP_M,
                   min_segment_m=MIN_SEGMENT_M):
    """
    Cluster GPS points into road segments.
    Returns a list of segment dictionaries with segment_index 0, 1, 2, ...
    """
    points = clean_points(points)
    if len(points) < 2:
        return []

    segments = []
    current = _new_segment(points[0])
    previous = points[0]

    for point in points[1:]:
        gap = point["video_time_sec"] - previous["video_time_sec"]
        step = haversine_m(previous["latitude"], previous["longitude"],
                           point["latitude"], point["longitude"])

        if gap > max_gap_sec:
            # GPS lost for a while: close this segment, start a new one here.
            segments.append(current)
            current = _new_segment(point)
            previous = point
            continue

        if step < min_step_m:
            # Jitter or standing still: stay in the segment, add no distance.
            current["end_time"] = point["video_time_sec"]
            previous = point
            continue

        _extend(current, point, step)
        previous = point

        if current["length_m"] >= segment_length_m:
            segments.append(current)
            current = _new_segment(point)   # next segment starts where this ended

    # Last piece: merge a very short one into the previous segment if they touch.
    if current["length_m"] > 0 or not segments:
        if (current["length_m"] < min_segment_m and segments
                and segments[-1]["end_time"] == current["start_time"]):
            last = segments[-1]
            last["end_lat"], last["end_lon"] = current["end_lat"], current["end_lon"]
            last["end_time"] = current["end_time"]
            last["length_m"] += current["length_m"]
            last["points"] += current["points"] - 1
        elif current["length_m"] > 0:
            segments.append(current)

    for index, segment in enumerate(segments):
        segment["segment_index"] = index
        segment["length_m"] = round(segment["length_m"], 1)
    return segments


def load_gps_points(conn, video_id):
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT video_time_sec, latitude, longitude FROM gps_points "
        "WHERE video_id = ? ORDER BY video_time_sec", (video_id,)).fetchall()
    return [dict(r) for r in rows]


def save_segments(conn, video_id, segments):
    """
    Replace the segments of a video and link detections to them by video time.
    Returns the number of detections assigned.
    """
    conn.execute("UPDATE detections SET segment_id = NULL WHERE video_id = ?", (video_id,))
    conn.execute("DELETE FROM road_segments WHERE video_id = ?", (video_id,))

    assigned = 0
    for position, seg in enumerate(segments):
        cursor = conn.execute(
            "INSERT INTO road_segments (video_id, segment_index, start_lat, start_lon, "
            "end_lat, end_lon) VALUES (?, ?, ?, ?, ?, ?)",
            (video_id, seg["segment_index"], seg["start_lat"], seg["start_lon"],
             seg["end_lat"], seg["end_lon"]))
        seg["segment_id"] = cursor.lastrowid

        is_last = position == len(segments) - 1
        upper = "<=" if is_last else "<"
        result = conn.execute(
            f"UPDATE detections SET segment_id = ? WHERE video_id = ? "
            f"AND video_time_sec >= ? AND video_time_sec {upper} ?",
            (seg["segment_id"], video_id, seg["start_time"], seg["end_time"]))
        assigned += result.rowcount
    conn.commit()
    return assigned


def main():
    parser = argparse.ArgumentParser(description="Build road segments from GPS points")
    parser.add_argument("--video", type=int, default=1, help="video_id")
    parser.add_argument("--db", default=DB_PATH, help="path to potholes.db")
    parser.add_argument("--save", action="store_true", help="write to the database")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print("ERROR: database not found:", args.db)
        return

    conn = sqlite3.connect(args.db)
    points = load_gps_points(conn, args.video)
    if len(points) < 2:
        print(f"Video {args.video} has {len(points)} GPS points. "
              "At least 2 are needed (load the GPS log first).")
        conn.close()
        return

    segments = build_segments(points)
    print("=" * 66)
    print(f"ROAD SEGMENTS  (video {args.video}, {len(points)} GPS points, "
          f"{SEGMENT_LENGTH_M:.0f} m segments)")
    print("=" * 66)
    print(f"{'Index':<7}{'Start (s)':>10}{'End (s)':>9}{'Length (m)':>12}{'GPS points':>12}")
    for s in segments:
        print(f"{s['segment_index']:<7}{s['start_time']:>10.1f}{s['end_time']:>9.1f}"
              f"{s['length_m']:>12}{s['points']:>12}")

    if args.save:
        assigned = save_segments(conn, args.video, segments)
        print(f"\nSaved {len(segments)} segments; {assigned} detections linked.")
    else:
        print("\n(Print only. Use --save to write to the database.)")
    conn.close()


if __name__ == "__main__":
    main()
