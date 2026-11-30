# System Architecture

Diagrams are written in Mermaid. They render on GitHub, in VS Code (Markdown
Preview Mermaid Support extension) and at https://mermaid.live, where they can
be exported as PNG/SVG for the report or slides.

## 1. Component architecture

```mermaid
flowchart LR
    subgraph Browser["Browser (web/)"]
        UI[Dashboard UI<br/>index.html · app.js · styles.css]
        AUD[Web Audio alarm]
    end
    subgraph Server["Python process (local, 127.0.0.1)"]
        API[dashboard.py<br/>Flask REST · SSE · MJPEG]
        ENG[engine.py<br/>MonitoringEngine]
        CAM[camera.py]
        FACE[face_landmarks.py<br/>MediaPipe Face Landmarker]
        DROW[drowsiness.py]
        DIST[distraction.py<br/>head pose · phone detector]
        ALR[alerts.py<br/>AlertManager]
        LOG[logger.py]
        CFG[config.py]
    end
    DB[(SQLite<br/>data/driver_monitor.db)]
    MOD[[models/<br/>face_landmarker.task<br/>efficientdet_lite0.tflite]]
    WEBCAM((Webcam /<br/>video file))

    WEBCAM --> CAM --> ENG
    ENG --> FACE --> ENG
    ENG --> DROW
    ENG --> DIST
    DROW --> ALR
    DIST --> ALR
    ALR --> ENG
    ENG --> LOG --> DB
    MOD --> FACE
    MOD --> DIST
    CFG -.-> ENG
    API <--> ENG
    API <--> LOG
    UI <-->|HTTP JSON / SSE / MJPEG| API
    UI --> AUD
```

## 2. Level-1 data-flow diagram

```mermaid
flowchart TB
    D((Driver)) -->|face image| P1[1.0 Capture frame]
    P1 -->|BGR frame| P2[2.0 Extract landmarks]
    P2 -->|478 landmarks| P3[3.0 Compute EAR / MAR]
    P2 -->|6 pose landmarks| P4[4.0 Estimate head pose]
    P1 -->|every Nth frame| P5[5.0 Detect phone]
    P3 -->|EAR, MAR, t| P6[6.0 Drowsiness analysis]
    P4 -->|yaw, pitch| P7[7.0 Looking-away analysis]
    P5 -->|score, box| P8[8.0 Temporal confirmation]
    P6 & P7 & P8 -->|active conditions| P9[9.0 Alert management]
    P9 -->|events| DS1[(D1 events)]
    P6 & P7 -->|1 Hz samples| DS2[(D2 metrics)]
    P9 -->|alarm level, message| O((Operator / dashboard))
    O -->|start, stop, calibrate, acknowledge, settings| P9
    DS1 & DS2 -->|history, CSV| O
```

## 3. Activity diagram — one processing cycle

```mermaid
flowchart TD
    A([Read frame]) --> B{Frame valid?}
    B -- no --> C{30 failures?}
    C -- no --> A
    C -- yes --> C1[Raise CAMERA_UNAVAILABLE<br/>retry every 3 s] --> A
    B -- yes --> D{Face model loaded?}
    D -- no --> P[Show frame only<br/>no detection claimed]
    D -- yes --> E[Run Face Landmarker]
    E --> F{Face found?}
    F -- no --> G[missing time += dt<br/>>= 3 s → FACE_NOT_VISIBLE]
    F -- yes --> H[EAR, MAR, head pose]
    H --> I[Drowsiness state machine]
    H --> J[Looking-away state machine]
    G --> K
    I --> K[Collect active conditions]
    J --> K
    A2[Phone detector every N frames<br/>M-of-N confirmation] --> K
    K --> L[AlertManager: start / continue / escalate / end events]
    L --> M[Write event rows + 1 Hz metrics]
    M --> N[Draw overlay, publish JPEG + status]
    N --> P
    P --> A
```

## 4. Eye-closure state machine (drowsiness.py)

```mermaid
stateDiagram-v2
    [*] --> Open
    Open --> Closed: EAR < closed threshold
    Closed --> Open: EAR > open threshold\n(duration < 0.5 s → blink,\n0.5–1.5 s → long blink)
    Closed --> Prolonged: closed ≥ 1.5 s
    Prolonged --> Open: EAR > open threshold\n(alarm stops)
    Closed --> Open: face lost > 1 s\n(abandoned, not counted)
    Prolonged --> Open: face lost > 1 s
```

## 5. Looking-away state machine (distraction.py)

```mermaid
stateDiagram-v2
    [*] --> Forward
    Forward --> Deviating: |Δyaw| > 30° or |Δpitch| > 20°
    Deviating --> Forward: back inside 80 % of limits\n(brief glance, ignored)
    Deviating --> LookingAway: deviation lasted ≥ 2 s
    LookingAway --> Recovering: back inside 80 % of limits
    Recovering --> LookingAway: deviates again
    Recovering --> Forward: forward for ≥ 0.7 s
```

## 6. Event lifecycle (alerts.py)

```mermaid
stateDiagram-v2
    [*] --> Active: condition true\n(INSERT event row, alarm unless in cooldown)
    Active --> Active: still true\n(keep peak evidence)
    Active --> Critical: active ≥ 5 s\n(re-arm alarm)
    Active --> Grace: condition false\n(alarm stops at once)
    Critical --> Grace: condition false
    Grace --> Active: true again within 2 s\n(same event, no duplicate)
    Grace --> [*]: false for 2 s\n(UPDATE ended_at, duration)
```

## 7. Database schema

```mermaid
erDiagram
    SESSIONS ||--o{ EVENTS : has
    SESSIONS ||--o{ METRICS : has
    SESSIONS {
        int id PK
        real started_at
        real ended_at
        text driver_label
        text source
        text status "running | completed | interrupted"
        int frames_processed
        real avg_fps
        text calibration_json
        text config_json "thresholds used"
        text notes
    }
    EVENTS {
        int id PK
        int session_id FK
        text event_type
        text severity "warning | critical | system"
        real started_at
        real ended_at
        real duration_s
        text evidence_json
    }
    METRICS {
        int id PK
        int session_id FK
        real ts
        int face_present
        real ear
        real mar
        real yaw
        real pitch
        real perclos
        real fatigue_index
        real attention
        real fps
    }
```

Deleting a session cascades to its events and metrics (`ON DELETE CASCADE`).
Each session stores the full configuration used, so results can always be traced
back to the exact thresholds.

## 8. Threading model

* **Main thread** — Flask server (one worker thread per HTTP request, `threaded=True`).
* **monitor-loop thread** — reads frames and runs the pipeline. It publishes a
  status dictionary and a JPEG under a lock and notifies a `Condition`, which
  wakes the Server-Sent Events generators.
* **audio-alarm thread** — only when *Also beep on this computer* is enabled.
* In `--headless` mode the loop runs on the main thread because macOS only
  allows GUI windows there.
