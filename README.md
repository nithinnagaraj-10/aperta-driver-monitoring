<img src="web/brand/logo-on-light.svg" width="240" alt="Aperta">

# Aperta — driver drowsiness and distraction monitoring

*Eyes open. Mind on the road.* (Aperta - Latin/Italian for "open"; formerly
DriveSense. Brand guide: [docs/BRAND.md](docs/BRAND.md).)

A real-time academic prototype that watches a camera feed and detects visual
signs of driver **drowsiness** (prolonged eye closure, PERCLOS, long blinks,
yawning) and **distraction** (sustained head turns, a phone in view, face out
of view). It raises visual and audible alarms, stores every event in a local
SQLite database and shows everything on a live web dashboard.

> **Safety notice.** This is a student prototype, **not** a certified vehicle
> safety system. Visual indicators cannot diagnose fatigue. Test only with
> recorded videos or while stationary. Never drive tired or use a phone while
> driving to test it.

---

## Features

| Area | What it does | Status |
|---|---|---|
| Computer vision | MediaPipe Face Landmarker (478 landmarks + blink blendshapes) · Eye Aspect Ratio · Mouth Aspect Ratio · solvePnP head pose · EfficientDet-Lite0 phone detection | Implemented |
| **Adaptive eye detection** | Learns each eye's own open/closed level from robust percentiles, fuses geometry with MediaPipe's learned blink score, compensates head pitch, weights the better-seen eye, bounds drift with calibration, works from the first second (provisional levels) | Implemented, unit-tested on narrow / wide / asymmetric eye profiles |
| Lighting | Brightness check every frame; CLAHE + gamma boost for dark or flat frames before landmark detection | Implemented |
| Drowsiness | Prolonged eye closure (time-based) · blinks and long blinks · PERCLOS (60 s) · yawns · fatigue index | Implemented |
| Distraction | Sustained head turn vs. a calibrated **or automatically learned** forward pose · phone detection with M-of-N confirmation | Implemented |
| **Escalating alerts** | Five levels - advisory, warning, critical, emergency, system - each with its own sound pattern, tempo and loudness ramp, plus spoken prompts. Critical alarms are never held back by cooldowns; an acknowledgement mutes the current level but a new escalation breaks through | Implemented |
| **Dynamic UI** | The whole dashboard is lit by the live risk level (teal → amber → orange → red → strobing emergency), video frame glow, warning lamps, alert banner, full-screen emergency countdown | Implemented |
| **Incident capture** | Annotated snapshot when each incident starts, escalates or becomes an emergency, stamped with time and severity; reviewed automatically when the session ends | Implemented |
| **PDF reports** | Risk score, statistics, written summary, timeline, severity analysis, risk periods, incident table, snapshots, precautions | Implemented (reportlab + matplotlib) |
| **Data export** | Session JSON, events / measurements / snapshot CSVs, ML-ready dataset ZIP (per-session time series, labelled episodes, snapshots, schema README) | Implemented |
| **Emergency safety net** | Contacts, "Are you OK?" countdown, auto-cancel on recovery, SOS button, all-clear, location sharing, delivery by ntfy push / webhook / email / SMS | Implemented; email & SMS need credentials ([docs/EMERGENCY.md](docs/EMERGENCY.md)) |
| Emergency services | Number shown and included in alerts | **Never dialled automatically** (by design) |
| Vehicle actions | Hazard lights / controlled slowdown interface | **Interface only - no vehicle connected, nothing simulated** ([docs/VEHICLE_INTEGRATION.md](docs/VEHICLE_INTEGRATION.md)) |
| **Predictive drowsiness** | Learns the driver's normal blinking, PERCLOS, yawning and head nods, then fits the 5-minute fatigue trend: "drowsy in ~X min at this rate" + an early advisory before classic thresholds fire (transparent trend analysis, not a trained model) | Implemented |
| **Driver profiles** | Per-driver eye levels, forward pose, resting mouth (personal yawn threshold) and blink baseline remembered across sessions (numbers only, deletable) | Implemented |
| **Explainable risk** | Live safety score = sum of named factors ("Eyes closed +70", "Head turned +40"...), shown as a *Why* list | Implemented |
| **What-if projection** | 10-minute projection of the fatigue trend with a widening uncertainty band, labelled as a projection | Implemented |
| **Response intelligence** | Response time, acknowledged / self-corrected / ignored, escalation before response, improvement afterwards, relapses, responsiveness score | Implemented |
| **Alert-fatigue control** | Advisories chime once then stay visual; faster escalation for drivers who ignore alerts; varied voice wording with a 60 s gap | Implemented |
| **Recovery detection** | Risk returns to safe only after sustained normal behaviour (fatigue 60 s, emergency 120 s, distraction 15 s); lapses restart the clock | Implemented |
| **Black box** | 4 s-before / 3 s-after clips of every incident (JPEG sequence, no codec), merged timeline of incidents, escalations, responses, recoveries and emergency steps | Implemented |
| **Voice assistant** | Context-aware spoken prompts; opt-in hands-free "I'm OK" / "help" during alarms only | Implemented (speech recognition depends on the browser) |
| **Rest recommendations** | Break advice from driving time, time of day, fatigue trend and microsleeps; nearby rest stops from OpenStreetMap on request | Implemented; nearby search needs GPS + internet and public Overpass servers are often busy (map-search links as fallback) |
| **Simulation Lab** | 7 scripted scenarios through the real pipeline with expected-vs-observed checks; flagged `simulated`, never alert anyone | Implemented (also run as automated tests) |
| **Performance & reliability** | Per-stage timing, latency p95, FPS, CPU, memory, camera health and a 5-part detection reliability score; low reliability pauses fatigue learning, never alarms | Implemented |
| **Insights & privacy** | Cross-session trends, time-of-day risk, recurring problems, alert effectiveness, CSV; data overview, retention, delete Lab sessions / all data | Implemented |
| Other | Screen wake lock during sessions · GPS speed · SQLite with additive migrations · 184 automated tests | Implemented |

Event types: `PROLONGED_EYE_CLOSURE`, `DROWSINESS_WARNING`, `LOOKING_AWAY`,
`PHONE_DETECTED`, `FACE_NOT_VISIBLE`, `CAMERA_UNAVAILABLE`.

---

## Live web version (runs in the browser)

**Try it: https://aperta-driver-monitoring.vercel.app** (allow the camera; nothing is uploaded).
Every push to `main` redeploys it automatically.

[`live/`](live/) is a browser port of the detection, alert, risk and emergency logic.
MediaPipe runs **inside the visitor's browser** (WebAssembly + GPU), so anyone can use
their own webcam from a link and no video ever leaves their device. It is a static
site deployed on Vercel; sessions are kept in the browser's local storage and emergency
alerts go out as ntfy push notifications.

```bash
python live/test/serve.py 8090      # local preview with the same security headers as Vercel
cd live && node --test test/core.test.mjs   # logic tests
```

The desktop Python app (below) still has the richest feature set: PDF reports,
black-box clips, email/Telegram alerts, the Simulation Lab and analytics.

---

## Quick start

### macOS

```bash
cd driver-monitoring-system
python3.12 -m venv .venv            # Python 3.10–3.12 recommended
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python scripts/download_models.py   # two model files, a few MB each
python main.py --check              # verifies packages, models, alert channels and camera
python main.py                      # opens http://127.0.0.1:8000
```

The first time, macOS asks whether Terminal (or your IDE) may use the camera.
If you declined, enable it in **System Settings → Privacy & Security → Camera**
and restart the terminal.

### Windows (PowerShell)

```powershell
cd driver-monitoring-system
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
python scripts\download_models.py
python main.py --check
python main.py
```

### Other ways to run

```bash
python main.py --headless                      # plain OpenCV window: Q quit, C calibrate, A acknowledge
python main.py --headless --source clip.mp4    # analyse a recorded video
python main.py --port 8080 --no-browser
```

---

## Using the dashboard

1. **Start monitoring** — choose *Webcam* (camera number 0 is usually the built-in
   camera) or *Recorded video* to upload a file.
2. Just drive: within a few seconds the eye model adapts to *your* eyes
   ("adapted to you") and learns where "forward" is for this camera position.
   **Calibrate** (look at the road, eyes open, 4 s) is optional and anchors the
   model for extra precision.
3. The page colour shows the live risk level. Alerts escalate from a soft
   chime to a siren; tap **I'm alert** (or press Space) to respond.
4. **End session** - the Review tab opens with the risk score, incident
   snapshots, timeline, risk periods and precautions. Download the **PDF
   report** or the data (JSON / CSV / ML dataset ZIP) there.
5. **Safety net** - add emergency contacts and (optionally) share location.
6. **Settings** edits every threshold live; changes are saved to `data/settings.json`.

Browsers only allow sound after a click, so the alarm is enabled by the
*Start monitoring* click. Use *Sound on/off* to toggle it.

---

## How detection works (short version)

| Indicator | Method | Default trigger |
|---|---|---|
| Eye closure | Per-eye EAR = (‖p2−p6‖ + ‖p3−p5‖) / (2‖p1−p4‖), normalised to the driver's own learned open/closed levels and fused with the blink blendshape; closed below 50 % of the range, open above 65 % | (fixed 0.20 / 0.23 only before the first ~0.5 s or with adaptation off) |
| Blink / long blink | Closure duration < 0.5 s / 0.5–1.5 s | — |
| **Prolonged eye closure** | Eyes continuously closed | ≥ 1.5 s |
| PERCLOS | Time-weighted % of the last 60 s with eyes closed | ≥ 15 % (needs ≥ 30 s of data) |
| Yawn | Inner-lip opening / mouth width above 0.6 | for ≥ 1.5 s |
| **Drowsiness warning** | Any of: PERCLOS ≥ 15 %, ≥ 3 long blinks, ≥ 3 yawns in 60 s | clears after 10 s calm |
| Head pose | `cv2.solvePnP` on 6 landmarks vs a generic 3-D face, angles relative to calibration | — |
| **Looking away** | \|yaw\| > 30° or \|pitch\| > 20° | sustained ≥ 2 s, clears after 0.7 s forward |
| **Phone detected** | EfficientDet-Lite0 (COCO "cell phone") every 3rd frame, score ≥ 0.45 | 4 of last 8 runs |
| **Face not visible** | No usable landmarks | ≥ 3 s |
| **Camera unavailable** | 30 consecutive failed reads | auto-reconnect every 3 s |
| **Emergency level** | Eyes closed ≥ 4 s, or a critical alarm unanswered for 10 s | starts the 15 s "Are you OK?" countdown |

Full explanations are in [`docs/PROJECT_REPORT.md`](docs/PROJECT_REPORT.md).

### Calibrating thresholds by hand

1. Run `python main.py`, start a session and watch *Eye openness (EAR)*.
2. Note your open-eye EAR (typically 0.25–0.35) and your closed-eye EAR (< 0.12).
3. Set *Eye closed below EAR* roughly 70 % of the open value, and
   *Eye open again above EAR* about 0.03 higher. Or simply press **Calibrate**.
4. Glasses with reflections lower the measured EAR; calibrate while wearing them.

---

## Testing

```bash
python -m pytest -v                         # all automated tests
python -m pytest tests/test_drowsiness.py   # one module
python -m unittest discover -s tests -t .   # works even without pytest
```

The automated tests use synthetic landmark coordinates and a scripted face
test-double so the decision logic can be checked against known ground truth.
They do **not** prove real-camera accuracy — for that, follow
[`docs/EVALUATION.md`](docs/EVALUATION.md) and run `scripts/evaluate.py` on
labelled recordings. Manual test cases are in [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

### Hostile and stress testing

```bash
python -m pytest tests/test_hostile.py   # every API route attacked with malformed/huge/malicious input
python -m pytest tests/test_torture.py   # broken & extreme videos through the REAL models, corrupted data files
python scripts/stress.py 300             # 5-minute load/soak test on a real server (throw-away data)
```

* **Hostile API tests**: wrong types, NaN/infinity, 2 MB strings, deeply nested
  JSON, path traversal, header injection, oversized ids, upload attacks,
  start/stop spam, and 8 threads hammering the API at once. No route may
  return a 500 or a traceback.
* **Browser attacks**: a malicious page open in the same browser cannot start
  the webcam, press SOS, delete data or read reports (cross-site and
  DNS-rebinding requests are refused with 403).
* **Torture tests**: black, white, noise, strobe, 2x2, 4K, portrait, grayscale,
  1 fps and 120 fps videos, plus zero-byte, truncated, random-bytes and text
  files posing as video, all through the real MediaPipe models. Corrupted
  settings, contacts, profile and database files must not stop the app.
* **Soak result** (5 min, 34 concurrent clients, real models): 37,482 API
  requests, 21,727 live-status messages, 9,320 video frames, 422 abrupt
  disconnects - **0 errors**, memory flat (~260 MB), no leaked threads.

---

## Project structure

```
driver-monitoring-system/
├── main.py              entry point: web dashboard, --headless, --check
├── engine.py            processing pipeline + background loop (coordinator)
├── camera.py            webcam / video capture, failure handling, FPS
├── face_landmarks.py    MediaPipe Face Landmarker, EAR, MAR, drawing
├── drowsiness.py        eye-closure state machine, blinks, PERCLOS, yawns
├── distraction.py       head pose, looking-away logic, phone detector + confirmation
├── adaptive.py          per-driver adaptive eye model + learned forward pose
├── alerts.py            event lifecycle, cooldown, 5-level escalation, alarm sound
├── risk.py              live / incident / session risk scoring, recommendations
├── incidents.py         incident snapshot capture (background writer)
├── report.py            PDF session report
├── emergency.py         contacts + "Are you OK?" countdown + dispatch workflow
├── notifiers.py         ntfy / webhook / email / SMS delivery
├── vehicle.py           vehicle adapter interface (default: nothing connected)
├── predict.py           fatigue trend, early warning, what-if projection
├── profiles.py          per-driver learned levels across sessions
├── responses.py         driver response intelligence
├── recovery.py          sustained-recovery detection
├── blackbox.py          merged session timeline
├── rest.py              break recommendations + OpenStreetMap places
├── sim.py               Testing & Simulation Lab (synthetic camera, scripted face, scenarios)
├── perf.py              performance and detection reliability
├── analytics.py         multi-session insights
├── privacy.py           data overview, retention, deletion
├── logger.py            SQLite storage, migrations, summaries, CSV/JSON export
├── dashboard.py         Flask REST API, SSE, MJPEG
├── config.py            every threshold and setting
├── web/                 frontend (index.html, styles.css, app.js) — no build step, works offline
│   ├── brand/           logo, favicon and app icons (generated by scripts/build_brand.py)
│   └── fonts/           Barlow Semi Condensed (OFL) - brand typeface
├── scripts/
│   ├── download_models.py
│   └── evaluate.py      precision/recall/F1/latency/false alarms per hour
├── tests/               184 automated tests
├── models/              downloaded model files (git-ignored)
├── data/                SQLite DB, logs, uploads (git-ignored)
└── docs/                report, architecture, evaluation, test report, demo & viva
```

**Change from the suggested structure:** `engine.py` was added. `main.py` now only
parses arguments and starts the right mode; the per-frame pipeline lives in
`engine.py` so the web dashboard, the OpenCV window and the evaluation script
all run exactly the same code.

---

## REST API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/stream` | live status (Server-Sent Events) |
| GET | `/video_feed` | annotated video (MJPEG) |
| GET | `/api/status`, `/api/health` | snapshot / health |
| POST | `/api/session/start` | `{"source": "0" or path, "driver": "name"}` |
| POST | `/api/session/stop` | stop the current session |
| POST | `/api/upload` | multipart `video` file → returns a `source` path |
| POST | `/api/calibrate`, `/api/calibrate/clear` | calibration |
| POST | `/api/alarm/ack` | mute alarm |
| GET | `/api/events?session_id=&limit=` | events |
| GET / DELETE | `/api/sessions`, `/api/sessions/<id>` | history, summary + timeline, delete |
| GET | `/api/export/events.csv?session_id=` | CSV export |
| GET | `/api/export/metrics.csv?session_id=` | measurement CSV |
| GET / PUT | `/api/settings` | read / change thresholds |
| POST | `/api/models/reload` | reload models after downloading |
| GET | `/api/sessions/<id>/review` | risk analysis + incident snapshots |
| GET | `/api/sessions/<id>/report.pdf` | PDF report (`?inline=1` to view) |
| GET | `/api/snapshots/<id>.jpg` | one incident snapshot |
| GET | `/api/export/session/<id>.json` | everything for a session |
| GET | `/api/export/incidents.csv?session_id=` | snapshot index |
| GET | `/api/export/dataset.zip[?session_id=]` | ML dataset bundle |
| GET | `/api/emergency` | workflow state, channels, vehicle capabilities, log |
| GET/POST/PUT/DELETE | `/api/emergency/contacts[/<id>]` | emergency contacts |
| POST | `/api/emergency/cancel`, `/sos`, `/all-clear`, `/test` | emergency actions |
| POST | `/api/location` | browser GPS fix |
| GET | `/api/sessions/<id>/blackbox`, `/api/clips/<id>/<n>.jpg` | black-box timeline and clip frames |
| GET | `/api/rest/nearby` | places to stop near the last GPS fix (OpenStreetMap) |
| GET / DELETE | `/api/profiles[/<key>]` | driver profiles |
| GET / POST | `/api/lab/scenarios`, `/api/lab/run`, `/api/lab/result/<id>` | Simulation Lab |
| GET | `/api/analytics[.csv]?driver=&days=` | multi-session insights |
| GET / POST | `/api/privacy`, `/api/privacy/apply-retention`, `/delete-simulated`, `/delete-all` | data controls |

---

## Privacy

* All processing is local; the server listens on `127.0.0.1` only.
* Continuous video is never written to disk. Measurements and events are stored
  in `data/driver_monitor.db`; one annotated snapshot per incident is stored in
  `data/incidents/` (turn off in *Settings → Incident snapshots*). Deleting a
  session deletes its snapshots.
* Contacts live in `data/emergency_contacts.json`; SMTP/Twilio secrets only in
  `.env` (both git-ignored). Location leaves the computer only inside an
  emergency alert to your own contacts.
* Videos you upload for testing are kept in `data/uploads/` — delete them when done.
* Get consent before recording anyone. Any session can be deleted from *History*.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `Could not open video source 0` | Close Zoom/Teams/FaceTime; try camera number 1; on macOS allow camera access for your terminal; on Windows check *Settings → Privacy → Camera*. |
| `Face landmark model not found` | `python scripts/download_models.py`, then restart (or `POST /api/models/reload`). |
| `CERTIFICATE_VERIFY_FAILED` when downloading on macOS | Run `/Applications/Python 3.12/Install Certificates.command`, or download the files manually (links in `docs/MODELS.md`). |
| `pip` cannot find `mediapipe` | Your Python is too new/old. Use Python 3.10–3.12 (64-bit). |
| Both `opencv-python` and `opencv-contrib-python` installed, `cv2` errors | `pip uninstall opencv-python opencv-contrib-python` then `pip install -r requirements.txt`. |
| Eyes always "closed" | Press **Calibrate**, improve lighting, or lower *Eye closed below EAR*. |
| Too many looking-away alarms | Calibrate with the camera in its final position; raise the yaw limit or *Alarm after turned for*. |
| No sound | Click anywhere on the page / check *Sound on*; browsers block audio until a click. |
| Low FPS | Raise *Run detector every N frames* for the phone detector, or set it off. |
| Port 8000 busy | `python main.py --port 8080` |

---

## Progress checklist

| Phase | Status |
|---|---|
| 1 Foundation — webcam, FPS, failure handling, clean exit | Implemented. Video-file path and failure handling tested automatically; **webcam must be verified on your machine** (no camera in the build environment). |
| 2 Face & eye landmarks — EAR, drawing, missing-face handling | Implemented; EAR/MAR maths unit-tested. **MediaPipe inference must be verified locally** (model download was blocked in the build environment). |
| 3 Drowsiness — time-based closure, blinks, PERCLOS, yawns, alarms | Implemented and unit-tested with synthetic timelines. |
| 4 Distraction — head pose, baseline, sustained deviation, phone | Implemented; head pose verified against synthetic projections; phone logic unit-tested. |
| 5 Alert engine, dashboard, SQLite, CSV | Implemented; API and storage covered by integration tests; UI reviewed in headless Chromium. |
| 6 Testing & debugging | 184 automated tests pass (adaptive eye model, alert levels, risk, emergency workflow, snapshots, PDF, exports added). Real-camera manual tests and accuracy measurements **not yet performed** — see `docs/TEST_REPORT.md`. |
| 8 Safety upgrade | Adaptive eye detection, low-light boost, 5-level alerts with voice, dynamic risk UI, incident snapshots, PDF reports, dataset export, emergency safety net. Verified end-to-end with a scripted test-double; **verify adaptive detection with a real camera and several people**. |
| 7 Submission documents | Report, architecture, evaluation protocol, demo plan, slides outline and viva Q&A in `docs/`. Results sections are left for your measured data. |

---

## Git checkpoints

```bash
git init && git add . && git commit -m "Aperta: initial working version"
# after you verify each phase on your machine:
git tag phase-1-verified   # etc.
```
