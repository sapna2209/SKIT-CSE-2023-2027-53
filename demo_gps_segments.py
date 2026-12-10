"""
demo_gps_segments.py

Sprint 2 - Week 16
End-to-end demo: GPS points -> road segments -> detections linked -> scores.
No real GPS log exists yet, so a SYNTHETIC straight drive (8 m/s) is generated
for video 1. It runs on a temporary COPY of potholes.db; the real database
is never changed.

Run:  python demo_gps_segments.py
"""
import os
import shutil
import sqlite3
import tempfile

from segment_builder import build_segments, save_segments
from segment_scoring import load_detections, score_video, save_results

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "potholes.db")
VIDEO_ID = 1
SPEED_MPS = 8.0
METRES_PER_DEG_LAT = 111195.0


def main():
    work_db = os.path.join(tempfile.mkdtemp(), "potholes_copy.db")
    shutil.copy(DB_PATH, work_db)
    conn = sqlite3.connect(work_db)

    duration = conn.execute("SELECT duration_sec FROM videos WHERE video_id = ?",
                            (VIDEO_ID,)).fetchone()[0]
    points = [{"video_time_sec": float(t),
               "latitude": 26.9124 + t * SPEED_MPS / METRES_PER_DEG_LAT,
               "longitude": 75.7873} for t in range(int(duration) + 1)]
    print(f"Synthetic GPS track: {len(points)} points over {duration:.0f} s at {SPEED_MPS} m/s\n")

    segments = build_segments(points)
    linked = save_segments(conn, VIDEO_ID, segments)
    print(f"{len(segments)} GPS segments built, {linked} detections linked.\n")

    results = score_video(load_detections(conn, VIDEO_ID))
    save_results(conn, VIDEO_ID, results)

    print(f"{'Segment':<9}{'Length (m)':>11}{'Potholes':>10}{'Score':>8}  Condition")
    for seg in conn.execute("SELECT segment_id, segment_index FROM road_segments ORDER BY segment_index"):
        sid, idx = seg
        r = next(x for x in results if x["segment_key"] == sid)
        print(f"{idx:<9}{segments[idx]['length_m']:>11}{r['pothole_count']:>10}"
              f"{r['road_score']:>8}  {r['road_condition']}")
    conn.close()


if __name__ == "__main__":
    main()
