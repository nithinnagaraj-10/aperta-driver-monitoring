# Evaluation protocol — producing real accuracy numbers

The automated tests prove the *logic* behaves as designed for known inputs.
They say nothing about how often the camera pipeline is right on real faces.
Report accuracy only from the procedure below, and only the numbers you measured.

## 1. Collect recordings safely

* Record while **seated at a desk** in front of a laptop/webcam, or in a
  **parked** car with the engine off. Never record while driving.
* Get written consent from every participant; record only what you need.
* Aim for at least 5 participants × 2 sessions × 3–5 minutes, with variety:
  glasses / no glasses, bright / dim light, different skin tones and camera heights.
* Follow a script so every recording contains each behaviour several times:

| Time | Action | Expected event |
|---|---|---|
| 0–10 s | Look straight ahead, eyes open (used for calibration) | — |
| … | 5 normal blinks | none |
| … | Close eyes ~2.5 s, three times | `PROLONGED_EYE_CLOSURE` |
| … | Quick glance to the side (< 1 s), three times | none |
| … | Turn head to a side window / down to a lap for ~4 s, three times | `LOOKING_AWAY` |
| … | Hold a phone in view for ~5 s, twice | `PHONE_DETECTED` |
| … | Three exaggerated yawns | yawns counted |
| … | Lean out of the frame for ~5 s | `FACE_NOT_VISIBLE` |
| … | Talk naturally for 30 s | none (false-alarm check) |

Save as `data/recordings/p01_s1.mp4` (MP4/MOV/AVI all work).

## 2. Label ground truth

Watch each video (VLC shows time to 0.1 s with *View → Status bar*) and write a
CSV next to it, one row per behaviour you performed:

```csv
event_type,start_s,end_s
PROLONGED_EYE_CLOSURE,24.3,26.9
LOOKING_AWAY,61.0,65.2
PHONE_DETECTED,90.5,95.8
FACE_NOT_VISIBLE,140.0,145.5
```

Label *what happened*, not what you expect the software to detect:
`start_s` is when the eyes closed / head started turning / phone appeared.
Ideally a second person labels the same videos and you check agreement.

## 3. Split the data — avoid leakage

* **Tuning set**: recordings of participants P01–P02. Adjust thresholds here.
* **Test set**: recordings of P03–P05, never looked at while tuning.
* Split **by participant** (or at least by recording session), never by
  cutting one video into pieces, because frames of the same person are highly
  correlated.

## 4. Run the evaluation

```bash
python scripts/evaluate.py --video data/recordings/p03_s1.mp4 \
       --labels data/recordings/p03_s1_labels.csv \
       --calibrate 8 --out docs/results/p03_s1.json
```

* `--calibrate 8` uses the first 8 s as the personal calibration (detections and
  labels inside this window are not scored).
* Video is processed frame-by-frame with media time, so results do not depend
  on how fast your laptop is; `processing_fps` *does* reflect your laptop speed.

## 5. Metrics produced

| Metric | Definition |
|---|---|
| TP / FP / FN | A detection is a TP if it starts inside a labelled episode of the same type (extended by `--tolerance`, default 1 s). Each label matches at most one detection. |
| Precision | TP / (TP + FP) |
| Recall | TP / (TP + FN) |
| F1 | 2·P·R / (P + R) |
| Mean latency | detection start − label start, over TPs. Includes the designed delays (1.5 s for prolonged closure, 2 s for looking away). |
| False alarms per hour | FP / video hours |
| Processing FPS | frames / wall-clock processing time |

## 6. Reporting template

Copy into the report and fill with **your** numbers (aggregate over the test
set: sum TP/FP/FN first, then compute precision/recall).

| Event type | TP | FP | FN | Precision | Recall | F1 | Mean latency (s) | False alarms / h |
|---|---|---|---|---|---|---|---|---|
| PROLONGED_EYE_CLOSURE | | | | | | | | |
| LOOKING_AWAY | | | | | | | | |
| PHONE_DETECTED | | | | | | | | |
| FACE_NOT_VISIBLE | | | | | | | | |

Also state: number of participants, total minutes, lighting conditions, camera
model and resolution, laptop CPU, and the thresholds used (stored with each
session in the database).

`DROWSINESS_WARNING` cannot be validated with acted behaviour — real fatigue
needs a sleep-deprivation study with ethics approval. Report it as a
demonstrated feature, not as a validated detector.
