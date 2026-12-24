# GPS Edge Cases and Interpolation Report

Project: Smart Pothole Detection System (CSE-S-17)
Sprint 2, Week 17 - Member 1 (Sanyam Singh)
Related requirements: FR-002, NFR-002 (error handling), NFR-003 (modular code)

## 1. What was added

| File | Change |
|---|---|
| `gps/gps_cleaning.py` (new) | `clean_gps_points`, `find_gaps`, `check_overlap`, `haversine_m` |
| `gps/gps_sync.py` | `interpolate_gps_with_status`, `summarize_sync`; `synchronize_video` now cleans the log, tolerates log edges, warns about gaps/no overlap, writes `gps_status` to the CSV |
| `gps/gps_parser.py` | One bad GPX point no longer aborts the file; missing-file and corrupt-GPX errors are clear; NMEA lines with empty position are skipped |
| `tests/test_gps_edge_cases.py` (new) | 46 unit tests |

`interpolate_gps()` keeps its old signature and behaviour (returns a dict or `None`).

## 2. How each edge case is handled

| Case | Handling | Frame status |
|---|---|---|
| Frame time equals a fix | Use that fix | `exact` |
| Frame between two fixes <= `max_gap_seconds` apart | Linear interpolation | `interpolated` |
| Missing fixes: neighbours > `max_gap_seconds` apart | No location is guessed; logged as a gap | `gap` |
| Frame just before first / after last fix (<= `edge_tolerance_seconds`, default 1 s) | Nearest fix reused | `edge_hold` |
| Frame far outside the log | No location | `out_of_range` |
| No GPS points at all | No location (`synchronize_video` raises an error) | `no_data` |
| NaN, None, out-of-range or (0, 0) coordinates | Point dropped | - |
| Naive (no timezone) timestamp | Point dropped | - |
| Duplicate timestamps / unsorted log | Sorted, first duplicate kept | - |
| GPS spike (speed > 60 m/s between fixes) | Point dropped | - |
| GPS log does not overlap the video | Warning logged | all `out_of_range` |
| Gap of more than 2 s between fixes | Warning logged with start, end, duration | - |

Unmatched frames keep `latitude`/`longitude` empty, so a pothole detected there is
stored without a location instead of with a wrong one.

## 3. Other fix

`interpolate_gps` rebuilt the full timestamp list for every frame, so cost grew
with frames x GPS points. `synchronize_video` now builds it once.

## 4. Test result

    python -m unittest tests.test_gps_edge_cases -v
    Ran 46 tests ... OK

## 5. Known limits

- Spike removal can drop a few good fixes if the log starts with a wrong point
  (it recovers after 3 rejected fixes and discards the wrong first point).
- Gaps are not filled by guessing. To fill them, raise `max_gap_seconds`
  (straight roads only; not recommended for curves).
- `max_speed_mps=60` suits road vehicles; lower it for a bike or walking test.
