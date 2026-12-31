# Road-Condition Scoring Module (final, v1.0)

Project: Smart Pothole Detection System (CSE-S-17)
Sprint 2 - Week 19: Finalize road-condition scoring module; document score ranges
Main file: `road_scoring.py`  |  Tests: `test_road_scoring.py` (29), `test_segment_scoring.py`, `test_full_pipeline.py`

## 1. What the module does
It takes the **unique potholes of one road segment** and returns a score from **0 (best) to 100 (worst)**
and a condition category. The map and dashboard (Sprint 3) use this score per segment.

    detections table -> pothole_tracker (unique potholes) -> segment_builder (GPS segments)
                     -> segment_scoring -> road_scoring (score per segment) -> road_segments table

## 2. How to use it
```python
from road_scoring import calculate_road_score

potholes = [
    {"confidence": 0.90, "bbox_area_ratio": 0.040},
    {"confidence": 0.80, "bbox_area_ratio": 0.060},
]
result = calculate_road_score(potholes, segment_length_m=30)
# {'pothole_count': 2, 'count_severity': 7.08, 'size_severity': 100.0,
#  'road_score': 53.54, 'road_condition': 'Moderate'}
```
- **Input:** one dictionary per unique pothole with `confidence` (0-1) and `bbox_area_ratio`
  (box area / frame area). Per-frame detections must go through `pothole_tracker.find_unique_potholes` first.
- **Optional:** `segment_length_m` (metres of the road segment).
- **Output:** `pothole_count` (potholes above the confidence threshold), `count_severity`, `size_severity`,
  `road_score` and `road_condition`.
- **Errors:** a `ValueError` with a clear message for a missing key, confidence outside 0-1, a negative area
  or a segment length of 0 or less.

## 3. Formula
    count severity = min( sum(confidence) / reference count , 1 ) x 100
    size severity  = min( confidence-weighted average area / reference area , 1 ) x 100
    road score     = 0.5 x count severity + 0.5 x size severity

Potholes with confidence below the threshold are ignored. The remaining ones count in proportion
to their confidence, so a 0.9 detection counts more than a 0.4 one.

## 4. Settings
| Setting | Value | Meaning |
|---|---|---|
| Confidence threshold | 0.35 | Potholes below this are ignored |
| Reference count | 20 | Confidence-weighted potholes per 25 m that give count severity 100 |
| Reference area | 0.04 | Average box area ratio that gives size severity 100 |
| Reference segment length | 25 m | The reference count is scaled by segment length / 25 m (minimum 0.4) |
| Weights | 0.5 / 0.5 | Count and size |

## 5. Score ranges
| Score | Condition | Meaning | Suggested map colour |
|---|---|---|---|
| 0 - 20 | Excellent | No potholes or only a few very small ones | Green |
| 20 - 40 | Good | A few small potholes | Light green |
| 40 - 60 | Moderate | Noticeable potholes or one large pothole | Yellow |
| 60 - 80 | Poor | Many potholes or several large ones | Orange |
| 80 - 100 | Very Poor | Severe damage: many large potholes | Red |

A score exactly on a limit belongs to the lower band (20 is Excellent, 80 is Poor).

## 6. Examples (one 25 m segment, all potholes with confidence 0.8)
| Potholes | Area 0.005 | Area 0.01 | Area 0.02 | Area 0.04 | Area 0.08 |
|---|---|---|---|---|---|
| 0 | 0.0 Excellent | 0.0 Excellent | 0.0 Excellent | 0.0 Excellent | 0.0 Excellent |
| 1 | 8.2 Excellent | 14.5 Excellent | 27.0 Good | 52.0 Moderate | 52.0 Moderate |
| 5 | 16.2 Excellent | 22.5 Good | 35.0 Good | 60.0 Moderate | 60.0 Moderate |
| 10 | 26.2 Good | 32.5 Good | 45.0 Moderate | 70.0 Poor | 70.0 Poor |
| 15 | 36.2 Good | 42.5 Moderate | 55.0 Moderate | 80.0 Poor | 80.0 Poor |
| 20 | 46.2 Moderate | 52.5 Moderate | 65.0 Poor | 90.0 Very Poor | 90.0 Very Poor |
| 25 | 56.2 Moderate | 62.5 Poor | 75.0 Poor | 100.0 Very Poor | 100.0 Very Poor |

Effect of segment length (5 potholes, confidence 0.8, area 0.02): 10 m gives 50.0 (Moderate),
25 m gives 35.0 (Good), 50 m gives 30.0 (Good).

## 7. Things to know when reading a score
- **One large pothole alone scores Moderate** (52). Size is half of the score and it reaches its maximum
  at an average area ratio of 0.04, so one big pothole is enough for 50 points of size severity.
- **Size caps at 0.04**: boxes of 0.04 and 0.08 give the same score.
- **Size depends on the camera.** Area ratio changes with camera position and height, so sizes from
  different recordings are not directly comparable (video 4 has much larger boxes than video 1).
- **Absolute pothole counts are inflated** because the tracker probably over-counts.
- The score is a **prototype severity indicator**, not an engineering road-safety rating.

## 8. Limits
- Settings come from 3 sample videos and synthetic GPS. They must be re-checked on real road footage
  and a real GPS log (Sprint 4 testing).
- The 25 m segment length assumes a driving speed of about 8 m/s.

## 9. Change history
| Week | Change |
|---|---|
| 12 | First scoring function: count and size severity, 5 condition bands |
| 14 | Confidence weighting; confidence threshold 0.25 to 0.35; count reference 10 to 20 (real detections) |
| 18 | Empty segments scored 0; count reference scaled by segment length; area reference 0.02 to 0.04 |
| 19 | Final cleanup: condition bands as one constant, `get_score_ranges()`, clearer input errors, this document |
