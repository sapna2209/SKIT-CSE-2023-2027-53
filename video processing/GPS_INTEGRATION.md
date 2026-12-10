# GPS matching in detection logging

## What changed

- `video processing/video_detection_fast.py` accepts a GPS file and the video recording start timestamp.
- GPS records are parsed and cleaned before matching.
- Each sampled video frame is matched to the GPS track using its UTC timestamp.
- Coordinates are interpolated only when the surrounding GPS fixes are no more than the configured gap apart.
- Matched latitude/longitude are saved in `database/detections`.
- Cleaned GPS track points are also saved in `database/gps_points` as video-relative seconds.
- If no reliable match exists, `detections.latitude` and `detections.longitude` are saved as SQL `NULL`.
- CSV, JSONL and summary outputs include GPS match information.

## Install GPS parser dependencies

From the project root:

```bash
pip install -r requirements-gps.txt
```

The project also requires its normal runtime dependencies, including OpenCV and Ultralytics.

## Run with GPS

From the project root (the folder containing `database`, `gps`, and `video processing`):

```bash
python "video processing/video_detection_fast.py" \
  --video "sample_video.mp4" \
  --weights "best.pt" \
  --gps "recording.gpx" \
  --recording-start "2026-12-10T14:30:00+05:30"
```

Use the actual recording start timestamp and include its timezone offset. The example timestamp is illustrative. The GPS file and video must belong to the same recording.

Supported GPS file extensions: `.gpx`, `.nmea`, `.log`, `.txt`.

Optional matching controls:

- `--max-gps-gap 5.0`: maximum gap, in seconds, between GPS fixes used for interpolation.
- `--gps-edge-tolerance 1.0`: allow nearest-fix reuse this many seconds just outside the GPS track.
- `--interval 30`: process every 30th video frame.

## Verify the database

Open `database/potholes.db` in SQLite and run:

```sql
SELECT
    detection_id,
    video_id,
    frame_number,
    video_time_sec,
    latitude,
    longitude
FROM detections
ORDER BY detection_id DESC
LIMIT 20;
```

Check GPS match totals:

```sql
SELECT
    COUNT(*) AS total_detections,
    COUNT(latitude) AS gps_matched,
    COUNT(*) - COUNT(latitude) AS gps_unmatched
FROM detections;
```

The `gps_points` table stores the cleaned track, while `detections` stores the matched coordinate for each detection.
