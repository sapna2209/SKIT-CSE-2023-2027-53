"""
road_scoring.py

Sprint 2 - Week 14 (thresholds refined from Week 12 version)
Road-condition scoring calculation (count, size and confidence -> score).

Formula (per road segment, over unique potholes i):
    count severity = min(sum(conf_i) / reference_count, 1) * 100
    size severity  = min(confidence-weighted mean(area_i) / reference_area, 1) * 100
    road score     = 0.5 * count severity + 0.5 * size severity
Confidence is used twice: low-confidence detections are filtered out,
and the remaining ones are weighted by their confidence.

Important:
- Input records must represent UNIQUE potholes, not every frame detection.
- bbox_area_ratio is bounding-box area / full frame area.
- The score is a prototype severity indicator, not an engineering road-safety rating.
"""

# Values refined in Week 14 using the unique potholes of sample_video.mp4
# (see threshold_tuning_report.md). Re-tune when GPS-based segments exist.
CONFIDENCE_THRESHOLD = 0.35         # was 0.25: drops the weakest quarter of potholes
REFERENCE_POTHOLE_COUNT = 20        # was 10: 10 saturated every segment
REFERENCE_AVERAGE_AREA_RATIO = 0.02  # kept: about the 83rd percentile of pothole sizes

COUNT_WEIGHT = 0.50
SIZE_WEIGHT = 0.50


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

    if score <= 20:
        return "Excellent"
    if score <= 40:
        return "Good"
    if score <= 60:
        return "Moderate"
    if score <= 80:
        return "Poor"
    return "Very Poor"


def calculate_road_score(
    detections,
    confidence_threshold=CONFIDENCE_THRESHOLD,
    reference_count=REFERENCE_POTHOLE_COUNT,
    reference_average_area=REFERENCE_AVERAGE_AREA_RATIO
):
    """
    Calculate the road-condition severity score.

    detections: one representative dictionary per unique pothole.
    Returns a dictionary containing the score and intermediate values.
    """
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
        {"confidence": 0.90, "bbox_area_ratio": 0.020},
        {"confidence": 0.80, "bbox_area_ratio": 0.030},
        {"confidence": 0.75, "bbox_area_ratio": 0.015},
        {"confidence": 0.85, "bbox_area_ratio": 0.025},
        {"confidence": 0.20, "bbox_area_ratio": 0.040},  # filtered out
    ]

    result = calculate_road_score(sample_detections)

    print("ROAD CONDITION SCORING RESULT")
    print("-" * 35)

    for key, value in result.items():
        print(f"{key}: {value}")
