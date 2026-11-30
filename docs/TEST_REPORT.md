# Test Report

This report separates four kinds of evidence and never mixes them:

| Kind | Meaning | Status |
|---|---|---|
| **Automated** | `pytest` / `unittest`, synthetic inputs, run in the build environment | 82 / 82 passed |
| **Simulated** | Scripted face test-double driving the full pipeline (engine → alerts → SQLite → API) | Included in the 82 automated tests |
| **Manual, real camera** | A person in front of a webcam following a checklist | **Not yet performed** — to be completed by the student (table in §4) |
| **Measured accuracy** | `scripts/evaluate.py` on labelled recordings | **Not yet performed** — see `EVALUATION.md` |

## 1. Build environment for the automated run

| Item | Value |
|---|---|
| Date | 15 October 2026 |
| OS | Linux x86-64 (cloud container, no camera, no display) |
| Python | 3.13 |
| Packages | opencv-contrib-python 5.0.0 · mediapipe 0.10.32 · numpy 2.5.3 · Flask 3.1.3 |
| Command | `python -m unittest discover -s tests -t .` (pytest was not installable in that environment; the tests are pytest-compatible) |
| Result | `Ran 82 tests … OK` |

Limitations of that environment: there was **no webcam** and the **MediaPipe
model download was blocked by the network policy**, so real face-landmark
inference, the webcam path and audio could not be exercised there. Nothing in
this report claims they were.

## 2. Automated test inventory

| File | Class | Tests | What is verified |
|---|---|---|---|
| test_face_landmarks.py | TestEyeAspectRatio | 6 | EAR on known coordinates (1/3), closed = 0, scale & rotation invariance, degenerate & invalid input |
| | TestMouthAspectRatio | 2 | MAR known value, degenerate mouth |
| | TestMeasureFace | 5 | EAR/MAR from a synthetic 478-point face, too few / NaN landmarks, tiny face rejected |
| test_drowsiness.py | TestEyeClosure | 8 | open eyes → nothing; short blink counted, not alerted; long blink; prolonged closure fires at 1.5 s not 1.4 s and recovers on opening; identical at 10/30/60 FPS; hysteresis; face loss abandons a closure; calibrated thresholds |
| | TestRollingIndicators | 7 | PERCLOS ≈ 20 % for a 0.8/0.2 s pattern; PERCLOS needs window coverage; long-blink warning and recovery; warning held during recovery period; yawn after 1.5 s counted once; talking is not yawning; blink rate ≈ 15/min |
| test_distraction.py | TestHeadPoseEstimation | 4 | Euler round trip; yaw/pitch recovered within 0.5° from projected landmarks; sign convention matches direction labels; invalid landmarks |
| | TestLookingAway | 8 | forward OK; brief glance filtered and timer reset; sustained turn fires after 2 s and recovers after 0.7 s; pitch; calibrated baseline; unreliable pose holds state; hysteresis band; smoothing |
| | TestPhoneConfirmation | 6 | 4-of-8 rule; sporadic false positives ignored; skipped frames not counted; clears after 2 s; detector optional when model missing / disabled |
| test_alerts.py | TestAlertManager | 10 | one event per episode with correct duration; merge gap; peak evidence; alarm stops on recovery; cooldown suppresses repeated alarm but still logs; escalation; acknowledge mutes then expires; priority; close_all; snapshot |
| test_storage_config.py | TestEventLogger | 6 | session/event/metric lifecycle and summary; CSV contents; delete cascades; crashed session marked interrupted; DB failure never raises; down-sampling |
| | TestConfig | 3 | type coercion; unknown/invalid/negative/non-editable rejected; save & reload, corrupt file ignored |
| test_integration.py | TestCamera | 5 | source parsing; invalid frames; missing file error; video read to end + release; FPS counter |
| | TestEnginePipeline | 4 | 14 s scripted video → exactly PROLONGED_EYE_CLOSURE, LOOKING_AWAY, FACE_NOT_VISIBLE with correct evidence, 280 frames, ~1 Hz metrics; no face model → no detection events; calibration baseline; camera unplugged → CAMERA_UNAVAILABLE logged, reconnect attempted, camera released |
| | TestWebAPI | 5 | health, settings validation; bad source → 409; full start/calibrate/ack/stop/summary/CSV/delete flow; upload validation and server-side file names; static files served without path traversal |
| | TestEvaluationMetrics | 3 | TP/FP/FN, precision, recall, F1, latency and false alarms/h on hand-computed examples |

## 3. Defects found and fixed during development

| # | Observed problem | Root cause | Files modified | Fix | Tests |
|---|---|---|---|---|---|
| 1 | Blink rate always 0.0 when analysing a video file | `t - (self._first_t or t)`: a start time of `0.0` is falsy in Python, so the span collapsed to zero | drowsiness.py | Explicit `is not None` check | `test_blink_rate` (was failing, now passes) |
| 2 | Same pattern could stop an event from ending if it became inactive at t = 0 | `ev.inactive_since or now` | alerts.py | Explicit `is not None` check | full suite re-run |
| 3 | Alertness gauge showed 0 when no face model was loaded, implying "not alert" | Score computed without a face detector | engine.py | Return `None` (shown as "—") when it cannot be computed; keep last value during short dropouts | `test_no_face_model_means_no_detection_events` asserts `attention is None` |
| 4 | Looking-away events stored `direction: forward` | Non-numeric evidence was overwritten during the 0.7 s recovery phase | engine.py | Store direction only while deviating | `test_scripted_drive_produces_expected_events` asserts `image-left` |
| 5 | Page `load` event never fired in Chromium | The never-ending MJPEG `<img src>` in the HTML held the load event | web/index.html, web/app.js | Start the stream from JavaScript after load | visual QA in headless Chromium |
| 6 | API tests wrote `data/settings.json` and uploads into the real project folder | Paths were module constants | dashboard.py, tests | `create_app(..., settings_path, upload_dir)` parameters | `TestWebAPI` uses a temp folder |
| 7 | Gauge number overlapped the needle hub; settings listed alphabetically | Absolute positioning; Flask sorts JSON keys | web/styles.css, web/app.js | Readout placed below the dial; fields ordered by the UI's own list | visual QA |
| 8 | `start_session(background=False)` reported "not running", so calibration could not be requested in headless mode | `running` was derived from the worker thread | engine.py | Explicit `_session_active` flag | `test_calibration_sets_baseline` |

## 4. Manual test cases (real camera) — to be completed

Run with `python main.py`, calibrate first unless stated. Record **Pass/Fail**
and what you observed. Do not fill in rows you did not run.

| ID | Scenario | Steps | Expected | Result | Notes |
|---|---|---|---|---|---|
| M1 | Webcam opens | Start, camera 0 | Live video, FPS shown | | |
| M2 | Clean exit | Stop; Ctrl+C in terminal; `--headless` + Q | Camera light turns off, no error | | |
| M3 | Normal open eyes | Look ahead 60 s | No events | | |
| M4 | Short blinks | Blink normally 10× | Blinks/min rises, no alarm | | |
| M5 | Prolonged closure | Close eyes 3 s | Red lamp + alarm after ~1.5 s; stops on opening; one event | | |
| M6 | Repeated blinking | 10 fast blinks | No prolonged-closure alarm | | |
| M7 | Long blinks | 3 × 1 s closures within a minute | Drowsiness warning | | |
| M8 | Yawning | 3 yawns ≥ 2 s within a minute | Yawns counted, drowsiness warning | | |
| M9 | Brief head turn | Look at side mirror position 1 s | No event | | |
| M10 | Sustained head turn | Look sideways 4 s | Looking-away alarm after ~2 s | | |
| M11 | Looking down | Look at lap 4 s | Looking-away (down) | | |
| M12 | Phone visible | Hold phone up 5 s | Phone lamp + event, confidence shown | | |
| M13 | Phone detector unavailable | Rename `models/efficientdet_lite0.tflite`, restart | "Phone detector off" message, rest works | | |
| M14 | Face leaves view | Lean out 5 s | Face-not-visible after 3 s | | |
| M15 | Glasses | Repeat M3–M5 with glasses | Note EAR change; recalibrate if needed | | |
| M16 | Reflections | Glasses + bright screen | Note false closures | | |
| M17 | Poor lighting | Dim room lights | Note detection quality | | |
| M18 | Camera disconnect | Unplug USB webcam during session | Camera lamp, CAMERA_UNAVAILABLE; resumes when re-plugged | | |
| M19 | Cooldown | Trigger M5 twice within 10 s | Two events, second without new alarm sound | | |
| M20 | Acknowledge | Trigger M10, press Acknowledge | Sound stops 15 s, event continues | | |
| M21 | Database + CSV | Stop, History → download both CSVs | Rows match the event log | | |
| M22 | Recorded video | Upload a video in the dashboard | Runs at normal speed, ends by itself | | |
| M23 | Performance | Note FPS on the dashboard for 2 min | Record min/avg FPS and CPU model | | |

## 5. Performance

Not measured on real hardware yet. Record the FPS shown on the dashboard and
the `processing_fps` from `scripts/evaluate.py` on your laptop, together with
the CPU model, resolution and whether phone detection was enabled.

## 6. Known limitations

* EAR depends on camera angle and eye shape; calibration reduces but does not
  remove this. Heavy reflections on glasses can look like closed eyes.
* The head-pose model is a generic face; absolute angles are approximate,
  which is why decisions use angles relative to the calibrated pose.
* Looking away from the camera is not the same as looking away from the road
  (mirror checks, a camera mounted off-axis).
* A phone in view may belong to a passenger; `PHONE_DETECTED` is evidence, not proof.
* Turning the head beyond ~60° can lose the face, so a long turn may end as
  `FACE_NOT_VISIBLE` rather than `LOOKING_AWAY`.
* `DROWSINESS_WARNING` thresholds come from literature defaults and have not
  been validated against real sleepiness in this project.
