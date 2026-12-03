# Threshold and Weight Refinement - Report

Project: Smart Pothole Detection System (CSE-S-17)
Sprint 2 - Week 14: Refine scoring thresholds/weights based on test results
Files: `threshold_tuning.py`, `tuning_output.txt`, `road_scoring.py`, `pothole_tracker.py`

## Why the Week 12 values had to change
The Week 13 tests used made-up potholes. Running the scorer on the real detections of
`sample_video.mp4` (3,206 per-frame detections) showed two problems:

1. **The input was not unique potholes.** The same pothole appears in many frames, so the score
   was meaningless (count severity 100, score 87). `pothole_tracker.py` now groups detections
   by box overlap across frames, giving **136 unique potholes**.
2. **The count reference (10) saturated every segment.** With 3-second segments, scores were
   71 to 100 and could not tell good stretches from bad ones.

## Measured distribution (136 unique potholes)
| | min | 25% | median | 75% | 90% | max |
|---|---|---|---|---|---|---|
| confidence | 0.264 | 0.329 | 0.423 | 0.537 | 0.603 | 0.721 |
| area ratio | 0.001 | 0.003 | 0.006 | 0.012 | 0.031 | 0.139 |

## Changes
| Setting | Old | New | Reason |
|---|---|---|---|
| Confidence threshold | 0.25 | **0.35** | Removes the weakest third (87 of 136 kept). Pothole confidence is low overall (median 0.42), so 0.5 would remove too many. |
| Count reference | 10 | **20** | Spreads the 3-second segment scores over four bands (Good to Poor) instead of 51-96. |
| Area reference | 0.02 | **0.02 (kept)** | Larger than 83% of potholes, so only really large potholes reach full size severity. |
| Weights | 0.5 / 0.5 | **0.5 / 0.5 (kept)** | No evidence in the data for favouring count or size; kept simple and explainable. |

Resulting segment scores (3 s segments): 73.1 (Poor), 51.2 (Moderate), 51.9 (Moderate),
39.0 (Good), 67.3 (Poor). Full comparison grid: `tuning_output.txt`.

## Limits of this tuning
- It uses one 15-second video, so the values are provisional.
- The pothole tracker is approximate: a pothole that moves a lot between frames can be split
  into two. 136 unique potholes in 15 seconds is probably an over-count.
- The count reference depends on segment length. It must be re-tuned once GPS-based segments
  exist (Week 16).
