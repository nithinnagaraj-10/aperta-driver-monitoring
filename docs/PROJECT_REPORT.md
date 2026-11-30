# Aperta: A Real-Time Driver Drowsiness and Distraction Detection System Using Facial Landmarks

*Academic project report — draft. Sections marked **[TO COMPLETE]** need data
that only you can produce (your measurements, screenshots, names). Do not fill
them with invented values.*

---

## Abstract

Driver drowsiness and inattention contribute to a large share of road crashes,
yet most vehicles on the road have no way of noticing either. This project
builds a low-cost, camera-based prototype that runs on an ordinary laptop
without a GPU, cloud service or paid API. A MediaPipe Face Landmarker extracts
478 facial landmarks from each frame. From these, the system computes the Eye
Aspect Ratio (EAR) to track eye closure, the Mouth Aspect Ratio (MAR) to detect
yawns, and the head's yaw and pitch through a Perspective-n-Point solution.
Time-based state machines convert these signals into six distinct events —
prolonged eye closure, drowsiness warning (PERCLOS, long blinks, yawns),
looking away, phone detected (EfficientDet-Lite0), face not visible and camera
unavailable — with debouncing, cooldowns, escalation and explicit recovery
rules to limit false alarms. A short personal calibration adapts thresholds to
each driver and camera position. Events and 1 Hz measurements are stored in
SQLite and presented on a local web dashboard with live video, warning lamps,
an alertness gauge, session history and CSV export. 82 automated tests verify
the measurement maths and decision logic. **[TO COMPLETE: one sentence with
your measured precision/recall and FPS, or state that real-camera evaluation is
future work.]**

**Keywords:** driver monitoring, drowsiness detection, eye aspect ratio, PERCLOS,
head pose estimation, MediaPipe, computer vision

---

## 1. Introduction

Driving demands continuous visual attention. Two failure modes are especially
dangerous: **drowsiness**, where the driver's alertness decays and the eyes
close for longer and longer periods, and **distraction**, where attention moves
away from the road — to a phone, a passenger or something outside. Both can be
partly observed from the driver's face: closed eyes, slow blinks, yawning, a
head turned away, or a phone in hand.

Driver-monitoring systems (DMS) using an interior camera are now appearing in
new cars, and the European Union requires *Driver Drowsiness and Attention
Warning* in new vehicles (Regulation (EU) 2019/2144). Such systems are usually
proprietary and expensive. This project investigates how far an open,
software-only prototype on commodity hardware can go, and — equally important —
where its limits are.

## 2. Problem statement

Design and implement a real-time system that, using only a standard camera and
a laptop CPU, detects visual indicators of drowsiness and distraction, alerts
the driver promptly with few false alarms, records every event for later
review, and is honest about its own uncertainty.

## 3. Objectives

1. Capture video from a webcam or a recorded file robustly, handling failures.
2. Extract facial landmarks and compute eye and mouth measurements per frame.
3. Detect prolonged eye closure using elapsed time, separate from normal blinks.
4. Compute rolling fatigue indicators: PERCLOS, long-blink count, yawn count.
5. Estimate head orientation and detect sustained deviation from a calibrated
   forward pose while ignoring brief glances.
6. Detect a visible mobile phone with a pretrained detector, independently of head pose.
7. Convert detections into distinct, de-duplicated events with cooldown,
   escalation and recovery, and sound an alarm.
8. Store sessions, events and measurements in a database; export CSV.
9. Provide a clear live dashboard suitable for demonstration.
10. Verify the logic with automated tests and provide a protocol for measuring
    real-world accuracy.

## 4. Existing systems and their limitations

| Approach | Examples | Limitations |
|---|---|---|
| Vehicle-behaviour based | Steering-pattern analysis, lane-departure warnings | React only after driving degrades; can't see a phone or a turned head |
| Physiological sensors | EEG, ECG, skin conductance | Intrusive wearables, impractical for daily driving |
| Commercial camera DMS | OEM interior-camera systems, aftermarket devices | Closed, costly, dedicated IR hardware; not open to study or modification |
| Typical student / tutorial projects | dlib 68-point EAR scripts | Frame-count thresholds that change with FPS, one alarm per frame, no calibration, no logging, no evaluation, often outdated APIs |

## 5. Proposed system

Aperta is a local Python application with a browser dashboard.

* **Landmarks:** MediaPipe Face Landmarker (Tasks API), 478 points, CPU real time.
* **Drowsiness:** EAR with hysteresis; time-based prolonged-closure detection;
  blink classification; PERCLOS, long blinks and yawns in a rolling 60 s window.
* **Distraction:** solvePnP head pose relative to a calibrated baseline, with
  smoothing, a 2 s sustain rule and a 0.7 s recovery rule; EfficientDet-Lite0
  phone detection with 4-of-8 temporal confirmation.
* **Alert engine:** one event per episode, merge gap, per-type cooldown,
  escalation, acknowledge, priority-ordered alert reason.
* **Storage and UI:** SQLite, CSV export, Flask API with Server-Sent Events and
  MJPEG streaming, instrument-cluster style dashboard.
* **Improvements over the basic brief:** personal calibration, PERCLOS-based
  drowsiness warning, alarm escalation and acknowledge, recorded-video upload
  for safe testing, an offline evaluation tool that computes event-level
  metrics, session timelines and privacy controls (delete a session, local-only server).

## 6. Literature review

**Eye Aspect Ratio.** Soukupová and Čech [1] showed that a simple ratio of
vertical to horizontal eye-landmark distances reliably indicates eye openness
and can detect blinks in real time from facial landmarks. EAR is nearly
invariant to scale and in-plane rotation, which makes it robust to distance
from the camera; it depends on eye shape, which motivates per-person calibration.

**PERCLOS.** Research for the US National Highway Traffic Safety Administration
by Wierwille et al. [2] introduced the percentage of time the eyelids are
closed over a period as a drowsiness measure. Dinges and Grace [3] found
PERCLOS to be among the most reliable ocular indicators of lapses in vigilance.
This project uses an EAR-based approximation of PERCLOS.

**Facial landmark models.** MediaPipe [4] is a framework for on-device perception
pipelines. Its face pipeline couples the BlazeFace detector [5] with a face-mesh
regression network that predicts a dense 3-D surface from monocular video in
real time on mobile hardware [6]. This replaces the older dlib 68-point
predictor and gives more eye-contour points.

**Head pose.** Murphy-Chutorian and Trivedi [7] survey head-pose estimation and
discuss geometric methods that fit a 3-D model to 2-D facial features — the
approach used here via OpenCV's Perspective-n-Point solver [8].

**Distraction and risk.** Analysis of the 100-Car Naturalistic Driving Study [9]
found that glances away from the forward roadway longer than about two seconds
substantially increase near-crash/crash risk, which supports the 2 s sustain
rule used for `LOOKING_AWAY`.

**Object detection.** EfficientDet [10] introduced a scalable family of detectors;
EfficientDet-Lite0 is a mobile variant. It is trained on the COCO dataset [11],
which includes a *cell phone* class.

**Datasets and deep-learning approaches.** Public datasets such as YawDD [12]
for yawning and NTHU-DDD [13] for drowsiness support learned classifiers
(e.g., temporal deep networks [13]). They achieve good benchmark results but
need training data and GPUs; this project instead uses interpretable
geometric features that can be explained and tuned, leaving learned temporal
models as future work.

## 7. Requirements

### 7.1 Functional requirements

| ID | Requirement |
|---|---|
| FR1 | Capture frames from a webcam or video file and display them live with FPS. |
| FR2 | Detect the face and compute left/right EAR and MAR on each frame. |
| FR3 | Raise `PROLONGED_EYE_CLOSURE` when eyes stay closed ≥ a configurable time. |
| FR4 | Count blinks and long blinks; compute blink rate and PERCLOS over a rolling window. |
| FR5 | Detect yawns and raise `DROWSINESS_WARNING` when fatigue indicators exceed thresholds. |
| FR6 | Estimate yaw/pitch; raise `LOOKING_AWAY` after sustained deviation from the calibrated baseline. |
| FR7 | Detect a phone with confidence and temporal confirmation; raise `PHONE_DETECTED`. |
| FR8 | Raise `FACE_NOT_VISIBLE` and `CAMERA_UNAVAILABLE` when applicable. |
| FR9 | Sound an alarm and show a warning; support cooldown, escalation and acknowledge. |
| FR10 | Store sessions, events and measurements; show history and summaries; export CSV. |
| FR11 | Allow thresholds to be changed from the dashboard. |
| FR12 | Provide personal calibration. |

### 7.2 Non-functional requirements

| ID | Requirement |
|---|---|
| NFR1 | Real-time on a laptop CPU (target ≥ 15 FPS at 640×480). **[TO COMPLETE: measured value]** |
| NFR2 | Behaviour independent of frame rate (time-based logic). |
| NFR3 | No per-frame duplicate events; bounded false alarms. |
| NFR4 | Robust to camera, model and database failures without crashing. |
| NFR5 | Privacy: local processing, no stored video, local-only server, deletable data. |
| NFR6 | Maintainable: modular code, configurable thresholds, automated tests. |
| NFR7 | Usable: clear dashboard understandable in a short demonstration. |

## 8. Hardware and software requirements

| Hardware | Minimum |
|---|---|
| Processor | Any 64-bit dual-core CPU from the last ~8 years (Intel/AMD/Apple Silicon) |
| Memory | 4 GB RAM (8 GB recommended) |
| Camera | Built-in or USB webcam, 640×480 or better |
| GPU | Not required |

| Software | Version |
|---|---|
| OS | macOS 12+, Windows 10/11, or Linux |
| Python | 3.10 – 3.12 recommended |
| MediaPipe | ≥ 0.10.18 (installs OpenCV-contrib) |
| Flask | 3.x |
| NumPy | ≥ 1.24 |
| SQLite | bundled with Python |
| Browser | Current Chrome, Edge, Firefox or Safari |

## 9. Feasibility analysis

* **Technical:** all components are mature open-source libraries running on CPU;
  the pipeline was implemented and its logic verified by 82 automated tests.
* **Economic:** zero software cost; uses an existing laptop and webcam.
* **Operational:** browser dashboard needs no installation beyond Python;
  thresholds are adjustable without code changes.
* **Legal/ethical:** processes faces, so consent and data minimisation are
  built in; positioned strictly as a research prototype, not a safety device.

## 10. System architecture and design

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the component diagram, level-1
data-flow diagram, activity diagram, state machines and ER diagram.

Pipeline per frame: capture → landmarks → EAR/MAR → drowsiness state machine;
landmarks → head pose → looking-away state machine; every 3rd frame → phone
detector → M-of-N confirmation; all active conditions → AlertManager →
events (SQLite) + alarm + dashboard.

## 11. Algorithms

### 11.1 Eye Aspect Ratio

For six eye landmarks p1…p6 (corners p1, p4; upper lid p2, p3; lower lid p6, p5):

EAR = (‖p2 − p6‖ + ‖p3 − p5‖) / (2 ‖p1 − p4‖)

MediaPipe indices — right eye: 33, 160, 158, 133, 153, 144; left eye: 362, 385,
387, 263, 373, 380. The two eyes are averaged.

### 11.2 Eye-state machine with hysteresis

The eye is *closed* when EAR < T_close and *open* again only when EAR > T_open
(T_open > T_close). The gap stops noisy EAR values near the threshold from
creating false blinks. After calibration, T_close = 0.70·EAR_open and
T_open = 0.80·EAR_open, where EAR_open is the driver's median open-eye EAR over
4 s.

On re-opening, the closure duration d classifies the episode: d < 0.5 s blink;
0.5 ≤ d < 1.5 s long blink; while the eye remains closed, d ≥ 1.5 s raises
`PROLONGED_EYE_CLOSURE` immediately. All durations use timestamps, so the
behaviour is identical at 10 or 60 FPS (verified by a test).

### 11.3 PERCLOS and drowsiness warning

Each frame contributes its time interval Δt (capped at 0.5 s to ignore stalls),
labelled open or closed. PERCLOS = Σ closed Δt / Σ Δt over the last 60 s. It is
only judged after 30 s of data. A `DROWSINESS_WARNING` is raised if
PERCLOS ≥ 15 %, or ≥ 3 long blinks, or ≥ 3 yawns occur in the window, and it
clears only after 10 s with no indicator above threshold.

### 11.4 Yawn detection

MAR = mean of three inner-lip vertical distances (82–87, 13–14, 312–317) /
mouth-corner width (61–291). A yawn is MAR ≥ 0.6 sustained for 1.5 s, with
hysteresis at 0.48 so one long yawn counts once and talking (short openings)
does not count.

### 11.5 Head pose

Six landmarks (nose tip 1, chin 152, eye corners 33/263, mouth corners 61/291)
are matched to a generic 3-D face model expressed in OpenCV camera axes. With an
approximate pinhole camera (focal length = image width, centre = image centre),
`cv2.solvePnP` gives a rotation vector, converted to a matrix R and decomposed as
R = Rz(roll)·Ry(yaw)·Rx(pitch). The mean reprojection error is used as a
reliability check (> 25 px → pose ignored). Angles are smoothed with an
exponential moving average (α = 0.4) and compared to the calibrated baseline.

### 11.6 Looking-away decision

A deviation starts when |Δyaw| > 30° or |Δpitch| > 20°. It becomes
`LOOKING_AWAY` only if it lasts ≥ 2 s. It recovers only after the head stays
inside 80 % of the limits for 0.7 s. Unreliable or missing poses never start or
clear the event.

### 11.7 Phone detection

EfficientDet-Lite0 runs on every 3rd frame, restricted to the COCO class
*cell phone* with score ≥ 0.45. The event starts when ≥ 4 of the last 8 runs
contain a phone and ends after 2 s without one. It is kept independent of the
head-pose result because a phone in view does not prove use.

### 11.8 Alert management

For each event type the AlertManager keeps at most one open event. A condition
that becomes true opens an event (row inserted with evidence). While true, the
peak evidence is kept. If it becomes false, the alarm stops immediately but the
event stays open for a 2 s merge gap so a flicker does not create a duplicate.
An audible alarm for a type is not repeated within a 10 s cooldown; events
active for 5 s escalate to *critical* and re-arm the alarm. *Acknowledge* mutes
for 15 s. The on-screen reason is the highest-priority active event:
prolonged closure > looking away > phone > drowsiness > face not visible > camera.

### 11.9 Alertness index (dashboard only)

A heuristic 0–100 score: 100 − 0.5 × fatigue index, minus penalties for current
eye closure, looking away and phone. It is a visual summary, not a validated
measure, and is labelled as such.

## 12. Module description

| Module | Responsibility |
|---|---|
| `main.py` | Command-line entry; chooses web, headless or self-check mode |
| `engine.py` | Coordinator: per-frame pipeline, background loop, calibration, status publishing |
| `camera.py` | Webcam/video capture, invalid-frame and disconnect handling, FPS |
| `face_landmarks.py` | MediaPipe Face Landmarker wrapper, EAR, MAR, drawing |
| `drowsiness.py` | Eye-state machine, blinks, PERCLOS, yawns, drowsiness warning |
| `distraction.py` | Head pose, looking-away state machine, phone detector and confirmation |
| `alerts.py` | Event lifecycle, cooldown, escalation, acknowledge, optional local audio |
| `logger.py` | SQLite schema, sessions/events/metrics, summaries, CSV |
| `dashboard.py` | Flask REST API, Server-Sent Events, MJPEG stream, uploads |
| `config.py` | All thresholds and settings with validation and persistence |
| `web/` | Dashboard UI (HTML/CSS/JS, no build step, works offline) |
| `scripts/` | Model download; offline evaluation |

## 13. Database design

Three tables — `sessions`, `events`, `metrics` — with foreign keys and cascading
deletes (ER diagram in `ARCHITECTURE.md`). Events are inserted when they start
and updated when they end, so an in-progress event is visible and a crash leaves
a partial record rather than nothing. Sessions still marked *running* at
start-up are relabelled *interrupted*. Each session stores the configuration
used. Measurements are sampled at 1 Hz to keep the database small; no images are stored.

## 14. Implementation details

* MediaPipe Tasks API in VIDEO mode (the legacy `mp.solutions` API is absent from
  current releases); strictly increasing timestamps enforced.
* Live loop in a background thread; status published through a condition
  variable to Server-Sent Events; JPEG encoding rate-limited to 15 FPS.
* Recorded videos use frame-accurate media time, so analysis is deterministic.
* Browser alarm synthesised with the Web Audio API (no audio files);
  distinct patterns for critical, warning and system alerts.
* All failure paths (no camera, no model, DB error) degrade gracefully and are
  shown on the dashboard's health list.

## 15. Testing

See [`TEST_REPORT.md`](TEST_REPORT.md): 82 automated unit, integration and API
tests (all passing in the build environment), eight defects found and fixed with
root causes, and a 23-case manual test plan.

### 15.1 Results **[TO COMPLETE]**

Insert the filled manual test table and the evaluation table from
`EVALUATION.md` with your measured values, plus the dataset description
(participants, minutes, lighting, camera, CPU). If not measured, write
"Real-camera accuracy was not measured in this project" — do not estimate.

## 16. Limitations

* Visual indicators are proxies; they cannot establish fatigue.
* EAR varies with eye shape, camera angle, glasses and lighting; no IR camera,
  so night-time performance will be poor.
* Generic 3-D face model → approximate absolute angles; looking at the camera is
  not the same as looking at the road.
* Phone presence ≠ phone use; passengers can trigger it.
* Large head turns can lose the face, ending as `FACE_NOT_VISIBLE`.
* Thresholds are literature defaults tuned on few people; drowsiness warning is
  not validated against real sleepiness.
* Single-face assumption; a passenger's face could be picked up.

## 17. Future enhancements

* Near-infrared camera and illumination for night use and sunglasses.
* Gaze direction from the iris landmarks (468–477) in addition to head pose.
* Learned temporal model (e.g., LSTM/TCN over EAR, MAR, pose) trained on
  NTHU-DDD/YawDD, compared against the rule-based baseline.
* Hand-to-ear and hand-on-phone detection to separate phone use from presence.
* Edge deployment on a Raspberry Pi 5 / Jetson with a buzzer.
* Driver identification to load personal calibration automatically.
* Validation study with a driving simulator and ethics approval.

## 18. Conclusion

Aperta demonstrates that a modular, CPU-only system using modern facial
landmarks can detect several visual indicators of drowsiness and distraction
in real time, turn them into well-behaved alerts and keep an auditable record.
The emphasis on time-based logic, calibration, de-duplication and honest
reporting addresses common weaknesses of simple EAR scripts.
**[TO COMPLETE: summarise your measured results and what they show.]**

## References

[1] T. Soukupová and J. Čech, "Real-Time Eye Blink Detection using Facial Landmarks," in *21st Computer Vision Winter Workshop*, Rimske Toplice, Slovenia, 2016.

[2] W. W. Wierwille, S. S. Wreggit, C. L. Kirn, L. A. Ellsworth and R. J. Fairbanks, "Research on Vehicle-Based Driver Status/Performance Monitoring; Development, Validation, and Refinement of Algorithms for Detection of Driver Drowsiness," National Highway Traffic Safety Administration, Report DOT HS 808 247, 1994.

[3] D. F. Dinges and R. Grace, "PERCLOS: A Valid Psychophysiological Measure of Alertness as Assessed by Psychomotor Vigilance," Federal Highway Administration, Tech Brief FHWA-MCRT-98-006, 1998.

[4] C. Lugaresi et al., "MediaPipe: A Framework for Building Perception Pipelines," arXiv:1906.08172, 2019.

[5] V. Bazarevsky, Y. Kartynnik, A. Vakunov, K. Raveendran and M. Grundmann, "BlazeFace: Sub-millisecond Neural Face Detection on Mobile GPUs," arXiv:1907.05047, 2019.

[6] Y. Kartynnik, A. Ablavatski, I. Grishchenko and M. Grundmann, "Real-time Facial Surface Geometry from Monocular Video on Mobile GPUs," arXiv:1907.06724, 2019.

[7] E. Murphy-Chutorian and M. M. Trivedi, "Head Pose Estimation in Computer Vision: A Survey," *IEEE Transactions on Pattern Analysis and Machine Intelligence*, vol. 31, no. 4, pp. 607–626, 2009.

[8] G. Bradski, "The OpenCV Library," *Dr. Dobb's Journal of Software Tools*, 2000.

[9] S. G. Klauer, T. A. Dingus, V. L. Neale, J. D. Sudweeks and D. J. Ramsey, "The Impact of Driver Inattention on Near-Crash/Crash Risk: An Analysis Using the 100-Car Naturalistic Driving Study Data," NHTSA, Report DOT HS 810 594, 2006.

[10] M. Tan, R. Pang and Q. V. Le, "EfficientDet: Scalable and Efficient Object Detection," in *Proc. IEEE/CVF CVPR*, 2020, pp. 10781–10790.

[11] T.-Y. Lin et al., "Microsoft COCO: Common Objects in Context," in *Proc. ECCV*, 2014, pp. 740–755.

[12] S. Abtahi, M. Omidyeganeh, S. Shirmohammadi and B. Hariri, "YawDD: A Yawning Detection Dataset," in *Proc. 5th ACM Multimedia Systems Conference (MMSys)*, 2014, pp. 24–28.

[13] C.-H. Weng, Y.-H. Lai and S.-H. Lai, "Driver Drowsiness Detection via a Hierarchical Temporal Deep Belief Network," in *Computer Vision – ACCV 2016 Workshops*, Lecture Notes in Computer Science, Springer, 2017.

[14] Regulation (EU) 2019/2144 of the European Parliament and of the Council on type-approval requirements for motor vehicles … as regards their general safety and the protection of vehicle occupants and vulnerable road users, *Official Journal of the European Union*, L 325, 2019.

*Before submission, open each reference (Google Scholar / DOI) and confirm the
details against the version your institution requires.*
