"""
test_segment_builder.py

Sprint 2 - Week 16
Tests the GPS-based road-segment definition logic with synthetic GPS tracks.
Run:  python test_segment_builder.py
"""
import sqlite3

from segment_builder import haversine_m, build_segments, clean_points, save_segments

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


METRES_PER_DEG_LAT = 111195.0


def track(seconds, speed_mps=8.0, start_time=0.0, start_lat=26.9124, lon=75.7873):
    """Synthetic 1 Hz GPS track driving north at a constant speed."""
    return [{"video_time_sec": start_time + t,
             "latitude": start_lat + t * speed_mps / METRES_PER_DEG_LAT,
             "longitude": lon} for t in range(seconds + 1)]


print("=" * 70)
print("TEST 1: Distance")
print("=" * 70)
d = haversine_m(26.0, 75.0, 26.001, 75.0)
check("0.001 degree of latitude is about 111 m", abs(d - 111.2) < 1.0, f"({d:.1f} m)")
check("Same point has distance 0", haversine_m(26.0, 75.0, 26.0, 75.0) == 0.0)

print("\n" + "=" * 70)
print("TEST 2: Clustering a normal drive (15 s at 8 m/s = about 120 m, 25 m segments)")
print("=" * 70)
segs = build_segments(track(15))
check("4 segments (3 of 32 m and a last one of 24 m)", len(segs) == 4, f"({[s['length_m'] for s in segs]})")
check("Every segment is at least 25 m except possibly the last",
      all(s["length_m"] >= 25 for s in segs[:-1]))
check("Segments are indexed 0, 1, ...", [s["segment_index"] for s in segs] == list(range(len(segs))))
check("Segments are continuous in time",
      all(segs[i]["end_time"] == segs[i + 1]["start_time"] for i in range(len(segs) - 1)))
check("Segments cover the whole drive",
      segs[0]["start_time"] == 0 and segs[-1]["end_time"] == 15)
short_last = build_segments(track(13))
check("Short last piece (8 m) merged into the previous segment",
      len(short_last) == 3 and short_last[-1]["length_m"] > 30, f"({[s['length_m'] for s in short_last]})")
check("Shorter segment length gives more segments",
      len(build_segments(track(15), segment_length_m=10)) > len(segs))

print("\n" + "=" * 70)
print("TEST 3: Edge cases")
print("=" * 70)
gap_track = track(6) + track(6, start_time=20.0, start_lat=26.9133)
gap_segs = build_segments(gap_track, segment_length_m=500)
check("GPS gap over 5 s starts a new segment", len(gap_segs) == 2, f"({len(gap_segs)} segments)")

still = [{"video_time_sec": t, "latitude": 26.9124, "longitude": 75.7873} for t in range(20)]
check("Standing still gives no segments", build_segments(still) == [])

jitter = [{"video_time_sec": t, "latitude": 26.9124 + (t % 2) * 0.000002, "longitude": 75.7873}
          for t in range(20)]
check("GPS jitter under 1 m is ignored", build_segments(jitter) == [])

check("Fewer than 2 points gives no segments", build_segments(track(0)) == [])
check("Empty input gives no segments", build_segments([]) == [])

messy = track(15)[::-1] + [{"video_time_sec": 3.5, "latitude": 95.0, "longitude": 75.0}]
check("Unsorted input is sorted and invalid latitude dropped",
      len(clean_points(messy)) == 16 and len(build_segments(messy)) == 4)

print("\n" + "=" * 70)
print("TEST 4: Saving and linking detections")
print("=" * 70)
conn = sqlite3.connect(":memory:")
conn.executescript("""
CREATE TABLE road_segments (segment_id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL,
  segment_index INTEGER NOT NULL, start_lat REAL, start_lon REAL, end_lat REAL, end_lon REAL,
  pothole_count INTEGER DEFAULT 0, road_score REAL);
CREATE TABLE detections (detection_id INTEGER PRIMARY KEY, video_id INTEGER,
  video_time_sec REAL, segment_id INTEGER);
""")
conn.execute("INSERT INTO road_segments (video_id, segment_index) VALUES (1, 0)")  # old time segment
conn.executemany("INSERT INTO detections (video_id, video_time_sec) VALUES (1, ?)",
                 [(t,) for t in (0.0, 3.0, 6.9, 7.0, 10.0, 15.0)])
segs = build_segments(track(15))
split = segs[0]["end_time"]
assigned = save_segments(conn, 1, segs)
check("All 6 detections linked", assigned == 6, f"(split at {split} s)")
check("Old segment replaced, 4 saved", conn.execute("SELECT COUNT(*) FROM road_segments").fetchone()[0] == 4)
first = conn.execute("SELECT segment_id FROM detections WHERE video_time_sec = 3.0").fetchone()[0]
later = conn.execute("SELECT segment_id FROM detections WHERE video_time_sec = 10.0").fetchone()[0]
check("Early and late detections are in different segments", first != later)
check("Detection at the last second is included",
      conn.execute("SELECT segment_id FROM detections WHERE video_time_sec = 15.0").fetchone()[0] is not None)
save_segments(conn, 1, build_segments(track(15)))
check("Saving again does not duplicate segments",
      conn.execute("SELECT COUNT(*) FROM road_segments").fetchone()[0] == 4)
conn.close()

print("\n" + "=" * 70)
print(f"RESULT: {passed} passed, {failed} failed")
print("=" * 70)
