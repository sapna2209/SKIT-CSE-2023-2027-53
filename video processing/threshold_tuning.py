"""
threshold_tuning.py

Sprint 2 - Week 14
Refines scoring thresholds/weights using real detections from potholes.db.
It shows how pothole confidence and size are distributed and how the road
score changes with different settings.

Run:  python threshold_tuning.py
"""
import os
import sqlite3
from statistics import mean, median

from pothole_tracker import find_unique_potholes
from road_scoring import calculate_road_score

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "potholes.db")
VIDEO_ID = 1
WINDOW_SECONDS = 3


def percentile(values, p):
    values = sorted(values)
    index = round((len(values) - 1) * p / 100)
    return values[index]


def load_potholes():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM detections WHERE video_id = ?", (VIDEO_ID,))]
    conn.close()
    return rows, find_unique_potholes(rows)


def windows(potholes):
    groups = {}
    for p in potholes:
        groups.setdefault(int(p["video_time_sec"] // WINDOW_SECONDS), []).append(p)
    return [groups[k] for k in sorted(groups)]


def main():
    rows, potholes = load_potholes()
    conf = [p["confidence"] for p in potholes]
    area = [p["bbox_area_ratio"] for p in potholes]

    print("=" * 62)
    print("1. DE-DUPLICATION")
    print("=" * 62)
    print(f"Per-frame detections : {len(rows)}")
    print(f"Unique potholes      : {len(potholes)}")

    print("\n" + "=" * 62)
    print("2. DISTRIBUTION OF UNIQUE POTHOLES")
    print("=" * 62)
    print(f"{'':<14}{'min':>8}{'25%':>8}{'median':>8}{'75%':>8}{'90%':>8}{'max':>8}")
    for name, values in (("confidence", conf), ("area ratio", area)):
        print(f"{name:<14}{min(values):>8.3f}{percentile(values, 25):>8.3f}"
              f"{median(values):>8.3f}{percentile(values, 75):>8.3f}"
              f"{percentile(values, 90):>8.3f}{max(values):>8.3f}")

    print("\n" + "=" * 62)
    print("3. POTHOLES KEPT AT EACH CONFIDENCE THRESHOLD")
    print("=" * 62)
    for t in (0.25, 0.35, 0.45, 0.50):
        kept = sum(1 for c in conf if c >= t)
        print(f"threshold {t:.2f}: {kept:>4} kept ({kept / len(conf) * 100:.0f}%)")

    print("\n" + "=" * 62)
    print(f"4. ROAD SCORE PER {WINDOW_SECONDS}-SECOND SEGMENT FOR DIFFERENT SETTINGS")
    print("   (area reference 0.02)")
    print("=" * 62)
    segs = windows(potholes)
    print(f"{'conf':>6}{'count ref':>11}   scores of segments 0..{len(segs) - 1}")
    for t in (0.25, 0.35, 0.50):
        for ref in (10, 15, 20, 25):
            scores = [calculate_road_score(s, t, ref, 0.02)["road_score"] for s in segs]
            print(f"{t:>6.2f}{ref:>11}   {scores}")

    print("\n" + "=" * 62)
    print("5. SIZE REFERENCE")
    print("=" * 62)
    below = sum(1 for a in area if a < 0.02) / len(area) * 100
    print(f"Area reference 0.02 is larger than {below:.0f}% of potholes.")


if __name__ == "__main__":
    main()
