# Road-Segment Definition Using GPS Clustering - Design Report

Project: Smart Pothole Detection System (CSE-S-17)
Sprint 2 - Week 16: Design road-segment definition logic using GPS clustering
Files: `segment_builder.py`, `test_segment_builder.py`, `demo_gps_segments.py`, `gps_segment_demo_output.txt`

## Why segments are needed
A road score for a whole video hides which stretch of road is bad. Segments split the drive into
short stretches, each with its own pothole count and score (stored in `road_segments`), so the
map can colour each stretch (Sprint 3).

## Approach: sequential clustering of GPS points along the path
GPS points arrive in time order along the driven path. They are clustered one after another:

1. Clean: drop invalid coordinates and sort by time.
2. Walk through the points and add each point to the current segment, adding the distance
   (haversine, in metres) from the previous point.
3. When the path length of the segment reaches **25 m**, close it and start the next one at the same point.
4. A gap of more than **5 s** between GPS points closes the segment (GPS was lost).
5. Moves under **1 m** count as GPS jitter or standing still and add no distance.
6. A last piece shorter than **10 m** is merged into the previous segment.

Each segment stores start/end latitude and longitude and its start/end video time.
Detections are linked to a segment by video time (`detections.segment_id`).

## Why not DBSCAN or k-means?
Density clustering such as DBSCAN groups points by closeness in space. On a road it would merge
a road driven twice, or split a slow stretch from a fast one, and gives no ordered stretches.
Sequential clustering keeps segments ordered along the road, of equal length, and needs
no extra library.

## Parameters
| Parameter | Value | Reason |
|---|---|---|
| Segment length | 25 m | The Week 14 count reference (20 potholes) was tuned on 3 s windows, about 25 m at 8 m/s. |
| Max GPS gap | 5 s | Longer gaps mean unreliable positions. |
| Min step | 1 m | Typical phone GPS jitter. |
| Min last segment | 10 m | Avoids tiny segments with unreliable scores. |

The count reference in `road_scoring.py` depends on the segment length. If the segment length is
changed, the count reference must change with it.

## How it connects to the pipeline
    gps_points -> segment_builder (segments, detections linked) -> segment_scoring (road score per segment)

`segment_scoring.py` uses the linked `segment_id` automatically. Potholes outside the GPS time
range are skipped with a warning.

## Test result
`test_segment_builder.py`: 20 tests passed (distance, normal drive, GPS gap, standing still,
jitter, invalid and unsorted input, saving and re-saving). All three test files: 61 tests passed (`test_output.txt`).

Demo (`gps_segment_demo_output.txt`): synthetic 15 s drive at 8 m/s on a copy of the database gave
4 segments of 32, 32, 32 and 24 m with scores 81.6, 63.3, 45.7 and 67.3 (Very Poor to Moderate).

## Limits
- **No real GPS data exists yet** (`gps_points` is empty). The tests and demo use a synthetic straight
  track. The logic must be re-checked on a real GPS log (Week 17, edge cases).
- The 8 m/s speed behind the 25 m choice is an assumption, since the real driving speed is unknown.
- Straight-line synthetic tracks do not test curves, junctions or GPS noise on real roads.
