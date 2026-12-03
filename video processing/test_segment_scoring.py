"""
test_segment_scoring.py

Sprint 2 - Week 15
Tests pothole de-duplication and per-segment scoring.
Run:  python test_segment_scoring.py
"""
import sqlite3

from pothole_tracker import find_unique_potholes, box_iou
from segment_scoring import score_video, group_by_segment, save_results

passed = 0
failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name} {detail}")
    else:
        failed += 1
        print(f"FAIL  {name} {detail}")


_next_id = [0]


def det(frame, box, conf=0.8, area=0.01, fps=25, segment_id=None):
    """Make one fake detection row."""
    _next_id[0] += 1
    return {"detection_id": _next_id[0], "frame_number": frame,
            "video_time_sec": frame / fps,
            "x_min": box[0], "y_min": box[1], "x_max": box[2], "y_max": box[3],
            "confidence": conf, "bbox_area_ratio": area, "segment_id": segment_id}


def pothole_seen(first_frame, n_frames, box, **kw):
    return [det(first_frame + i, box, **kw) for i in range(n_frames)]


print("=" * 70)
print("TEST 1: De-duplication of per-frame detections")
print("=" * 70)
check("IoU of identical boxes is 1", box_iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0)
check("IoU of separate boxes is 0", box_iou((0, 0, 10, 10), (50, 50, 60, 60)) == 0.0)

one = pothole_seen(0, 10, (100, 100, 200, 200))
check("Same pothole in 10 frames -> 1 pothole", len(find_unique_potholes(one)) == 1)

two = one + pothole_seen(0, 10, (500, 300, 600, 400))
check("Two separate potholes -> 2 potholes", len(find_unique_potholes(two)) == 2)

short = pothole_seen(0, 2, (100, 100, 200, 200))
check("Seen in only 2 frames -> dropped as noise", len(find_unique_potholes(short)) == 0)

gap = (pothole_seen(0, 5, (100, 100, 200, 200))
       + pothole_seen(7, 5, (100, 100, 200, 200)))
check("Missed for 1 frame -> still 1 pothole", len(find_unique_potholes(gap)) == 1)

far_gap = (pothole_seen(0, 5, (100, 100, 200, 200))
           + pothole_seen(40, 5, (100, 100, 200, 200)))
check("Reappears after 35 frames -> 2 potholes", len(find_unique_potholes(far_gap)) == 2)

record = find_unique_potholes(pothole_seen(0, 4, (100, 100, 200, 200), conf=0.6, area=0.02))[0]
check("Record has mean confidence and median area",
      abs(record["confidence"] - 0.6) < 1e-9 and abs(record["bbox_area_ratio"] - 0.02) < 1e-9
      and record["frames"] == 4)

print("\n" + "=" * 70)
print("TEST 2: Grouping into segments")
print("=" * 70)
# 3 s windows at 25 fps: frames 0-74 = segment 0, frames 75-149 = segment 1
data = (pothole_seen(10, 5, (100, 100, 200, 200))
        + pothole_seen(20, 5, (400, 100, 500, 200))
        + pothole_seen(100, 5, (100, 100, 200, 200)))
groups, kind = group_by_segment(find_unique_potholes(data))
check("Time windows used when no segment_id", kind == "time")
check("2 potholes in segment 0, 1 in segment 1",
      len(groups.get(0, [])) == 2 and len(groups.get(1, [])) == 1)

gps_data = (pothole_seen(10, 5, (100, 100, 200, 200), segment_id=7)
            + pothole_seen(100, 5, (100, 100, 200, 200), segment_id=8))
groups, kind = group_by_segment(find_unique_potholes(gps_data))
check("segment_id used when present", kind == "gps" and sorted(groups) == [7, 8])

print("\n" + "=" * 70)
print("TEST 3: Scoring per segment")
print("=" * 70)
results = score_video(data)
check("One result per segment", len(results) == 2)
check("More potholes -> higher count severity",
      results[0]["count_severity"] > results[1]["count_severity"])
check("Scores are within 0-100", all(0 <= r["road_score"] <= 100 for r in results))
check("Empty video -> no results", score_video([]) == [])

print("\n" + "=" * 70)
print("TEST 4: Saving to the database")
print("=" * 70)
conn = sqlite3.connect(":memory:")
conn.executescript("""
CREATE TABLE road_segments (segment_id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL,
  segment_index INTEGER NOT NULL, start_lat REAL, start_lon REAL, end_lat REAL, end_lon REAL,
  pothole_count INTEGER DEFAULT 0, road_score REAL);
CREATE TABLE detections (detection_id INTEGER PRIMARY KEY, video_id INTEGER, segment_id INTEGER);
""")
conn.executemany("INSERT INTO detections (detection_id, video_id) VALUES (?, 1)",
                 [(d["detection_id"],) for d in data])
results = score_video(data)
save_results(conn, 1, results)
check("2 segments saved", conn.execute("SELECT COUNT(*) FROM road_segments").fetchone()[0] == 2)
check("Pothole counts saved",
      [r[0] for r in conn.execute("SELECT pothole_count FROM road_segments ORDER BY segment_index")] == [2, 1])
check("Detections linked to a segment",
      conn.execute("SELECT COUNT(*) FROM detections WHERE segment_id IS NOT NULL").fetchone()[0] == 15)
save_results(conn, 1, score_video(data))
check("Saving twice does not duplicate segments",
      conn.execute("SELECT COUNT(*) FROM road_segments").fetchone()[0] == 2)
conn.close()

print("\n" + "=" * 70)
print(f"RESULT: {passed} passed, {failed} failed")
print("=" * 70)
