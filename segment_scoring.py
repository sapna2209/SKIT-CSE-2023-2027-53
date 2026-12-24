"""
segment_scoring.py

Sprint 2 - Week 15 (GPS segments supported from Week 16)
Integrates scoring into the pipeline: detections -> unique potholes
-> per-segment aggregation -> road score saved in road_segments.

Segments:
- If detections already have a segment_id (GPS-based segments, Week 16),
  those segments are used.
- Otherwise the video is split into TIME windows of SEGMENT_SECONDS.
  This is a temporary stand-in until GPS clustering exists.

Usage:
    python segment_scoring.py                  (video 1, print only)
    python segment_scoring.py --video 1 --save (also write to potholes.db)
"""
import argparse
import os
import sqlite3

from pothole_tracker import find_unique_potholes
from road_scoring import calculate_road_score

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "potholes.db")
SEGMENT_SECONDS = 3.0


def load_detections(conn, video_id):
    """Read all detection rows of one video as dictionaries."""
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM detections WHERE video_id = ? ORDER BY frame_number",
        (video_id,)).fetchall()
    return [dict(row) for row in rows]


def group_by_segment(potholes, segment_seconds=SEGMENT_SECONDS):
    """
    Group unique potholes by segment.
    Returns {segment_key: [potholes]} and the type of key used
    ("gps" when segment_id exists, otherwise "time").
    """
    use_gps = any(p["segment_id"] is not None for p in potholes)
    groups = {}
    skipped = 0
    for pothole in potholes:
        if use_gps:
            if pothole["segment_id"] is None:
                skipped += 1      # outside the GPS time range: cannot be placed
                continue
            key = pothole["segment_id"]
        else:
            key = int(pothole["video_time_sec"] // segment_seconds)
        groups.setdefault(key, []).append(pothole)
    if skipped:
        print(f"Warning: {skipped} potholes are outside the GPS time range and were skipped.")
    return groups, ("gps" if use_gps else "time")


def score_video(detections, segment_seconds=SEGMENT_SECONDS):
    """Score every segment of one video. Returns a list of result dictionaries."""
    potholes = find_unique_potholes(detections)
    groups, kind = group_by_segment(potholes, segment_seconds)

    results = []
    for key in sorted(groups):
        result = calculate_road_score(groups[key])
        result["segment_key"] = key
        result["segment_type"] = kind
        result["potholes"] = groups[key]
        results.append(result)
    return results


def save_results(conn, video_id, results):
    """
    Write scores to road_segments and link detections to their segment.
    Existing GPS segments are updated; time segments are created.
    """
    if results and results[0]["segment_type"] == "time":
        # Remove earlier time-based segments of this video so --save can be re-run.
        conn.execute("UPDATE detections SET segment_id = NULL WHERE video_id = ?",
                     (video_id,))
        conn.execute("DELETE FROM road_segments WHERE video_id = ? AND start_lat IS NULL",
                     (video_id,))

    for result in results:
        if result["segment_type"] == "gps":
            segment_id = result["segment_key"]
            conn.execute(
                "UPDATE road_segments SET pothole_count = ?, road_score = ? "
                "WHERE segment_id = ?",
                (result["pothole_count"], result["road_score"], segment_id))
        else:
            cursor = conn.execute(
                "INSERT INTO road_segments "
                "(video_id, segment_index, pothole_count, road_score) "
                "VALUES (?, ?, ?, ?)",
                (video_id, result["segment_key"],
                 result["pothole_count"], result["road_score"]))
            segment_id = cursor.lastrowid
            ids = [i for p in result["potholes"] for i in p["detection_ids"]]
            conn.executemany(
                "UPDATE detections SET segment_id = ? WHERE detection_id = ?",
                [(segment_id, i) for i in ids])
    conn.commit()


def main():
    parser = argparse.ArgumentParser(description="Score road segments of a video")
    parser.add_argument("--video", type=int, default=1, help="video_id")
    parser.add_argument("--db", default=DB_PATH, help="path to potholes.db")
    parser.add_argument("--save", action="store_true", help="write scores to the database")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print("ERROR: database not found:", args.db)
        return

    conn = sqlite3.connect(args.db)
    detections = load_detections(conn, args.video)
    if not detections:
        print(f"No detections found for video {args.video}.")
        conn.close()
        return

    results = score_video(detections)
    kind = results[0]["segment_type"] if results else "time"
    print("=" * 62)
    print(f"ROAD SCORE PER SEGMENT  (video {args.video}, {kind} segments)")
    print("=" * 62)
    print(f"{'Segment':<9}{'Potholes':>9}{'Count':>8}{'Size':>8}{'Score':>8}  Condition")
    for r in results:
        print(f"{r['segment_key']:<9}{r['pothole_count']:>9}{r['count_severity']:>8}"
              f"{r['size_severity']:>8}{r['road_score']:>8}  {r['road_condition']}")

    if args.save:
        save_results(conn, args.video, results)
        print("\nScores saved to road_segments.")
    else:
        print("\n(Print only. Use --save to write to the database.)")
    conn.close()


if __name__ == "__main__":
    main()
