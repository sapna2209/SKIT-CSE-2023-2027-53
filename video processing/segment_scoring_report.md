# Scoring Integration into the Pipeline - Report

Project: Smart Pothole Detection System (CSE-S-17)
Sprint 2 - Week 15: Integrate scoring into pipeline (per-segment aggregation)
Files: `pothole_tracker.py`, `segment_scoring.py`, `test_segment_scoring.py`, `segment_scoring_output.txt`

## Pipeline
    detections table  ->  unique potholes  ->  group by segment  ->  road score  ->  road_segments table
                          (pothole_tracker)    (segment_scoring)     (road_scoring)

## Modules (NFR-003: separate modules)
| File | Job |
|---|---|
| `pothole_tracker.py` | Merges per-frame detections into unique potholes (IoU 0.2, max gap 3 frames, at least 3 frames) |
| `road_scoring.py` | Scores one group of unique potholes (0-100 and condition) |
| `segment_scoring.py` | Reads detections, groups potholes by segment, scores each segment, saves `pothole_count` and `road_score` in `road_segments` and links detections to their segment |

## Segment handling
- If detections already have a `segment_id`, those GPS segments are used (Week 16).
- If not, as today, the video is split into **3-second time segments**. This is a temporary
  stand-in because `gps_points` and `road_segments` are empty.
- `python segment_scoring.py` prints only. `--save` writes to `potholes.db` and can be re-run
  without duplicating segments.

## Result on sample_video.mp4
| Segment | Unique potholes | Count | Size | Score | Condition |
|---|---|---|---|---|---|
| 0 | 17 | 46.27 | 100.0 | 73.13 | Poor |
| 1 | 23 | 54.03 | 48.39 | 51.21 | Moderate |
| 2 | 24 | 58.93 | 44.96 | 51.94 | Moderate |
| 3 | 9 | 24.73 | 53.35 | 39.04 | Good |
| 4 | 14 | 34.51 | 100.0 | 67.25 | Poor |

## Testing
`test_segment_scoring.py`: 19 tests passed (de-duplication, grouping, scoring, database saving,
re-saving). With `test_road_scoring.py`, 41 tests pass in total (`test_output.txt`).

## Next
Week 16: define segments with GPS clustering. Scoring then uses `segment_id` automatically.
