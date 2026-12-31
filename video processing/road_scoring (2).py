"""
road_scoring.py

Road-condition scoring module (final version, Sprint 2 - Week 19).

Turns the unique potholes of one road segment into a score from 0 (best)
to 100 (worst) and a condition category.

Formula (per road segment, over unique potholes i):
    count severity = min(sum(conf_i) / reference_count, 1) * 100
    size severity  = min(confidence-weighted mean(area_i) / reference_area, 1) * 100
    road score     = 0.5 * count severity + 0.5 * size severity
Confidence is used twice: detections below the confidence threshold are
filtered out, and the remaining ones are weighted by their confidence.
The count reference is scaled by segment length (per 25 m).

Score ranges:
      0 - 20   Excellent
     20 - 40   Good
     40 - 60   Moderate
     60 - 80   Poor
     80 - 100  Very Poor

Important:
- Input records must represent UNIQUE potholes, not every frame detection
  (use pothole_tracker.find_unique_potholes first).
- bbox_area_ratio is bounding-box area / full frame area.
- The score is a prototype severity indicator, not an engineering road-safety rating.

Settings and the data behind them: threshold_tuning_report.md,
segment_scoring_refinement_report.md, SCORING_MODULE.md.
"""

__version__ = "1.0"

CONFIDENCE_THRESHOLD = 0.35          # minimum confidence of a pothole to count
REFERENCE_POTHOLE_COUNT = 20         # confidence-weighted potholes per 25 m that give count severity 100
REFERENCE_AVERAGE_AREA_RATIO = 0.04  # average box area ratio that gives size severity 100

REFERENCE_SEGMENT_LENGTH_M = 25.0    # segment length the count reference refers to
MIN_LENGTH_SCALE = 0.4               # shortest allowed scaling of the count reference

COUNT_WEIGHT = 0.50
SIZE_WEIGHT = 0.50

# (upper limit of the score, condition). A score equal to the limit belongs to that condition.
ROAD_CONDITION_BANDS = (
    (20, "Excellent"),
    (40, "Good"),
    (60, "Moderate"),
    (80, "Poor"),
    (100, "Very Poor"),
)


def filter_detections(detections, confidence_threshold=CONFIDENCE_THRESHOLD):
    """
    Keep valid detections that meet the confidence threshold.

    Each detection must contain:
        confidence
        bbox_area_ratio

    The caller must supply one representative record per unique pothole.
    """
    if not 0 <= confidence_threshold <= 1:
        raise ValueError("confidence_threshold must be between 0 and 1")

    valid_detections = []

    for detection in detections:
        if "confidence" not in detection or "bbox_area_ratio" not in detection:
            raise ValueError(
                "Each detection must contain 'confidence' and 'bbox_area_ratio'"
            )

        confidence = float(detection["confidence"])
        area_ratio = float(detection["bbox_area_ratio"])

        if not 0 <= confidence <= 1:
            raise ValueError("Detection confidence must be between 0 and 1")

        if area_ratio < 0:
            raise ValueError("bbox_area_ratio cannot be negative")

        if confidence >= confidence_threshold:
            valid_detections.append(detection)

    return valid_detections


def calculate_count_severity(
    detections,
    reference_count=REFERENCE_POTHOLE_COUNT
):
    """Calculate confidence-weighted count severity on a scale of 0 to 100."""
    if reference_count <= 0:
        raise ValueError("reference_count must be greater than zero")

    weighted_count = sum(
        float(detection["confidence"])
        for detection in detections
    )

    return min(weighted_count / reference_count, 1.0) * 100


def calculate_size_severity(
    detections,
    reference_average_area=REFERENCE_AVERAGE_AREA_RATIO
):
    """Calculate size severity using the confidence-weighted average box area."""
    if reference_average_area <= 0:
        raise ValueError("reference_average_area must be greater than zero")

    total_confidence = sum(
        float(detection["confidence"])
        for detection in detections
    )

    if total_confidence == 0:
        return 0.0

    average_area = sum(
        float(detection["confidence"]) * float(detection["bbox_area_ratio"])
        for detection in detections
    ) / total_confidence

    return min(average_area / reference_average_area, 1.0) * 100


def get_road_condition(score):
    """Convert a severity score into a condition category."""
    if not 0 <= score <= 100:
        raise ValueError("score must be between 0 and 100")

    for upper_limit, condition in ROAD_CONDITION_BANDS:
        if score <= upper_limit:
            return condition


def get_score_ranges():
    """Return the condition bands as (lower, upper, condition) tuples."""
    ranges = []
    lower = 0
    for upper_limit, condition in ROAD_CONDITION_BANDS:
        ranges.append((lower, upper_limit, condition))
        lower = upper_limit
    return ranges


def calculate_road_score(
    detections,
    confidence_threshold=CONFIDENCE_THRESHOLD,
    reference_count=REFERENCE_POTHOLE_COUNT,
    reference_average_area=REFERENCE_AVERAGE_AREA_RATIO,
    segment_length_m=None
):
    """
    Calculate the road-condition severity score.

    detections: one representative dictionary per unique pothole.
    segment_length_m: length of the road segment in metres. When given, the
    count reference is scaled by length / 25 m (never below 0.4 times).
    Returns a dictionary containing the score and intermediate values.
    """
    if segment_length_m is not None:
        if segment_length_m <= 0:
            raise ValueError("segment_length_m must be greater than zero")
        scale = max(segment_length_m / REFERENCE_SEGMENT_LENGTH_M, MIN_LENGTH_SCALE)
        reference_count = reference_count * scale

    valid_detections = filter_detections(
        detections,
        confidence_threshold
    )

    pothole_count = len(valid_detections)

    count_severity = calculate_count_severity(
        valid_detections,
        reference_count
    )

    size_severity = calculate_size_severity(
        valid_detections,
        reference_average_area
    )

    road_score = (
        COUNT_WEIGHT * count_severity
        + SIZE_WEIGHT * size_severity
    )

    return {
        "pothole_count": pothole_count,
        "count_severity": round(count_severity, 2),
        "size_severity": round(size_severity, 2),
        "road_score": round(road_score, 2),
        "road_condition": get_road_condition(road_score)
    }


if __name__ == "__main__":
    # Sample data: these records represent four UNIQUE potholes.
    sample_detections = [
        {"confidence": 0.90, "bbox_area_ratio": 0.040},
        {"confidence": 0.80, "bbox_area_ratio": 0.060},
        {"confidence": 0.75, "bbox_area_ratio": 0.030},
        {"confidence": 0.85, "bbox_area_ratio": 0.050},
        {"confidence": 0.20, "bbox_area_ratio": 0.080},  # filtered out
    ]

    result = calculate_road_score(sample_detections)

    print("ROAD CONDITION SCORING RESULT")
    print("-" * 35)

    for key, value in result.items():
        print(f"{key}: {value}")
