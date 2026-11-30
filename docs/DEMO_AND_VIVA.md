# Demonstration, Presentation and Viva Preparation

## 1. Demo-day checklist

**The day before**
- [ ] `python main.py --check` passes on the demo laptop (packages, models, camera).
- [ ] `python -m pytest` passes — have the terminal output ready to show.
- [ ] Models are in `models/` (the venue Wi-Fi may block downloads).
- [ ] A backup recorded video (`demo_backup.mp4`) of you performing every behaviour,
      in case the room lighting or camera fails.
- [ ] One or two finished sessions already in *History* to show summaries.
- [ ] Laptop charger, external webcam (optional), speakers or headphones.

**Before presenting**
- [ ] Close Zoom/Teams/other camera apps.
- [ ] Even, front-facing light; avoid a bright window behind you.
- [ ] `python main.py`, browser full screen, *Sound on*, volume up.
- [ ] Start a session and **Calibrate**.

**Live sequence (≈ 4 minutes)**
1. Normal driving pose — gauge high, all lamps dark, blinks counted, no alarm.
2. Close eyes 3 s — red *Eyes closed* lamp, critical alarm, event appears with duration.
3. Glance sideways for 1 s — nothing (explain debouncing).
4. Turn head away 4 s — amber *Looking away*, alarm; escalates to critical after 5 s.
5. Press **Acknowledge** — sound stops, event continues.
6. Hold phone up — *Phone* lamp with confidence; explain phone ≠ use.
7. Move out of frame — *No face* after 3 s.
8. Stop → **History** → summary, timeline, download CSV, open it in Excel.
9. **Settings** — change *Prolonged closure alarm after* to 1.0 s and show it applies live.

## 2. Short demo-video plan (2–3 minutes)

| Time | Shot | Narration |
|---|---|---|
| 0:00–0:15 | Title card + dashboard overview | Problem and what the system does |
| 0:15–0:35 | Start + calibration | Why calibration: eyes and camera positions differ |
| 0:35–1:05 | Blink vs prolonged closure, split screen face + dashboard | Time-based rule, one event per episode |
| 1:05–1:35 | Brief glance vs sustained turn | 2 s rule from naturalistic-driving research |
| 1:35–1:55 | Phone detection | Confidence and confirmation; presence ≠ use |
| 1:55–2:20 | History, timeline, CSV | Evidence stored, no video saved |
| 2:20–2:40 | Tests running + limitations slide | Honest scope: prototype, not certified |

Record at a desk, never while driving. Use screen recording (macOS: Shift-Cmd-5;
Windows: Win+Alt+R in Xbox Game Bar) plus a phone filming your face if needed.

## 3. Slide outline (12–14 slides)

1. **Title** — project name, team, guide, institution.
2. **Motivation** — drowsiness and distraction as crash factors; EU DDAW requirement.
3. **Problem statement & objectives** — the 10 objectives in brief.
4. **Existing approaches** — vehicle-based, physiological, commercial camera DMS; gaps.
5. **Proposed system** — feature table; what's new vs typical EAR scripts.
6. **Architecture** — component diagram (`ARCHITECTURE.md` §1).
7. **Facial landmarks & EAR** — 478-point mesh, EAR formula with eye image.
8. **Drowsiness logic** — eye-state machine, blink vs long blink vs prolonged, PERCLOS.
9. **Distraction logic** — head pose via solvePnP, baseline, 2 s / 0.7 s rules, phone M-of-N.
10. **Alert engine** — event lifecycle diagram: merge gap, cooldown, escalation, acknowledge.
11. **Dashboard & database** — screenshots from your machine, ER diagram.
12. **Testing** — 82 automated tests, defects fixed, manual test table; your measured metrics.
13. **Limitations & future work** — honest list; IR camera, gaze, learned models.
14. **Conclusion / live demo / questions.**

Use only screenshots you actually captured from the running app.

## 4. Likely viva questions and answers

**Q: What is the Eye Aspect Ratio and why use it?**
A ratio of the two vertical eyelid distances to the horizontal eye width from six
landmarks. Open eyes give ~0.25–0.35, closed eyes approach 0. It is cheap to
compute, roughly invariant to distance and in-plane rotation, and easy to explain.

**Q: Why time-based thresholds instead of "N consecutive frames"?**
Frame counts mean different durations at different FPS — 48 frames is 1.6 s at
30 FPS but 4.8 s at 10 FPS. Using timestamps keeps behaviour identical on any
laptop; a test checks 10, 30 and 60 FPS give the same result.

**Q: How do you tell a blink from drowsiness?**
Duration. Normal blinks are under ~0.5 s; 0.5–1.5 s closures are long blinks
(a fatigue sign that is counted); ≥ 1.5 s continuous closure is an immediate alarm.
Rolling PERCLOS and long-blink counts capture gradual fatigue.

**Q: What is PERCLOS?**
Percentage of eyelid closure over time — the proportion of a window (here 60 s)
during which the eyes are closed. Introduced in NHTSA-funded research and
found to correlate with lapses in vigilance.

**Q: Why hysteresis on the EAR threshold?**
EAR is noisy. With one threshold, values hovering near it would toggle open/closed
every frame and create fake blinks. Two thresholds (close below 0.20, open above
0.23) make the state stable.

**Q: Why calibrate?**
Eye shape, glasses and camera angle change the open-eye EAR from person to person,
and the camera is rarely straight in front of the driver. Calibration takes the
median of 4 s of measurements and makes thresholds relative to that person and mounting.

**Q: How is head pose estimated?**
Six 2-D landmarks are matched to a generic 3-D face model; OpenCV's solvePnP finds
the rotation and translation that project the model onto the image. The rotation
is converted to yaw/pitch/roll. Reprojection error is checked to reject bad fits.

**Q: Why 2 seconds for looking away?**
Naturalistic driving data (100-Car Study) associated glances away from the road
longer than about 2 s with a sharp rise in crash/near-crash risk; shorter glances
such as mirror checks are normal driving.

**Q: Is looking away from the camera the same as looking away from the road?**
No. That is a stated limitation: mirror checks or an off-axis camera can look the
same. Calibration with the camera in its final position reduces it; gaze tracking
would improve it.

**Q: How do you avoid repeated alarms every frame?**
The AlertManager keeps one open event per type, merges interruptions shorter than
2 s, and applies a 10 s cooldown before the same alarm sounds again. Events are
written once at start and updated at the end.

**Q: Why EfficientDet-Lite0 rather than YOLO?**
It reuses MediaPipe (already installed), runs on CPU, includes the COCO
*cell phone* class and avoids PyTorch and AGPL licensing. YOLO could be swapped in
behind the same interface if recall is insufficient.

**Q: Does a detected phone mean the driver is using it?**
No — a passenger may hold it. It is logged as its own event type and never merged
with the head-pose result. Detecting hands near the face would be future work.

**Q: What happens if the camera disconnects or the model is missing?**
After 30 failed reads `CAMERA_UNAVAILABLE` is raised and reconnection is attempted
every 3 s. A missing face model is reported on the dashboard and the app runs
camera-only without pretending to detect anything. Database errors are logged and
shown, never crash the loop.

**Q: How did you test it?**
82 automated tests: EAR maths on synthetic coordinates, state machines with
synthetic timelines, head pose against projected landmarks with known angles,
alert lifecycle, database and API. An integration test runs a scripted 14 s
video through the whole pipeline. Real accuracy is measured separately with
labelled recordings split by participant (`EVALUATION.md`).

**Q: What are precision and recall here?**
Event-level: a detection is a true positive if it starts within a labelled episode
of the same type. Precision = how many alarms were correct; recall = how many real
episodes were caught. We also report latency and false alarms per hour, which
matter more to a driver than frame accuracy.

**Q: Why not train a deep-learning model?**
Rule-based geometric features are explainable, need no training data or GPU, and
are a solid baseline. A learned temporal model on public datasets is listed as
future work and should be compared against this baseline.

**Q: How do you handle privacy?**
Processing is local, the server listens only on 127.0.0.1, frames are never saved,
only numbers are stored, sessions can be deleted, and recordings need consent.

**Q: What would be needed to make this a real product?**
IR camera for night and sunglasses, extensive validation across people and
conditions, functional-safety engineering, regulatory approval, embedded hardware
and integration with the vehicle — far beyond this prototype.

**Q: Why Flask and Server-Sent Events instead of Streamlit?**
The detector must run continuously in a background thread; Streamlit reruns the
whole script on interaction, which fits poorly with a long-running camera loop.
Flask + SSE gives a real backend API, a live push channel with no extra
dependencies, and a custom interface designed for the demo.
