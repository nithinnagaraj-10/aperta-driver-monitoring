"""
Offline evaluation on a labelled recording - produces REAL precision / recall /
F1, detection latency, false alarms per hour and processing FPS.

    python scripts/evaluate.py --video data/recordings/p01_s1.mp4 \
                               --labels data/recordings/p01_s1_labels.csv \
                               --calibrate 5 --out docs/results/p01_s1.json

Labels CSV (one row per ground-truth episode, times in seconds from the
start of the video; see docs/EVALUATION.md for the labelling protocol):

    event_type,start_s,end_s
    PROLONGED_EYE_CLOSURE,12.4,15.1
    LOOKING_AWAY,31.0,35.5

Matching rule (event level): a detected event is a true positive if it starts
inside a ground-truth episode of the same type extended by --tolerance seconds
at the end; each ground-truth episode can be matched once. Unmatched
detections are false positives, unmatched ground truth are false negatives.

Run several recordings and split by participant/session (never tune the
thresholds on the same recordings you report results for).
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@dataclass
class Episode:
    event_type: str
    start: float
    end: float


def load_labels(path: Path) -> List[Episode]:
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            s, e = float(row["start_s"]), float(row["end_s"])
            if e < s:
                raise ValueError(f"end before start in {row}")
            out.append(Episode(row["event_type"].strip(), s, e))
    return out


def match_events(predicted: List[Episode], truth: List[Episode], tolerance: float = 1.0,
                 duration_s: Optional[float] = None) -> Dict[str, dict]:
    """Event-level matching per event type. Returns metrics per type plus 'ALL'."""
    types = sorted({e.event_type for e in predicted} | {e.event_type for e in truth})
    results: Dict[str, dict] = {}
    tot = {"tp": 0, "fp": 0, "fn": 0, "latencies": []}
    for et in types:
        preds = sorted((p for p in predicted if p.event_type == et), key=lambda e: e.start)
        gts = sorted((g for g in truth if g.event_type == et), key=lambda e: e.start)
        used = [False] * len(gts)
        tp, latencies = 0, []
        for p in preds:
            for i, g in enumerate(gts):
                if not used[i] and g.start <= p.start <= g.end + tolerance:
                    used[i] = True
                    tp += 1
                    latencies.append(p.start - g.start)
                    break
        fp = len(preds) - tp
        fn = len(gts) - tp
        results[et] = _scores(tp, fp, fn, latencies, duration_s)
        tot["tp"] += tp
        tot["fp"] += fp
        tot["fn"] += fn
        tot["latencies"] += latencies
    results["ALL"] = _scores(tot["tp"], tot["fp"], tot["fn"], tot["latencies"], duration_s)
    return results


def _scores(tp, fp, fn, latencies, duration_s) -> dict:
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None and precision + recall > 0 else None)
    return {
        "tp": tp, "fp": fp, "fn": fn,
        "precision": None if precision is None else round(precision, 3),
        "recall": None if recall is None else round(recall, 3),
        "f1": None if f1 is None else round(f1, 3),
        "mean_latency_s": round(statistics.fmean(latencies), 2) if latencies else None,
        "false_alarms_per_hour": round(fp / (duration_s / 3600), 2) if duration_s else None,
    }


def run_video(video: Path, calibrate_s: float = 0.0) -> dict:
    import cv2
    from camera import Camera
    from config import AppConfig
    from engine import MonitoringEngine

    cfg = AppConfig.load()
    cfg.emergency.enabled = False          # offline evaluation must never alert real contacts
    cfg.incidents.capture_snapshots = False
    engine = MonitoringEngine(cfg, logger=None)
    if engine.face_detector is None:
        raise SystemExit(f"Cannot evaluate: {engine.face_model_error}")
    cam = Camera(str(video), realtime_video=False).open()
    predicted: List[Episode] = []
    frames, t = 0, 0.0
    wall0 = time.perf_counter()
    calibrated = calibrate_s <= 0
    if not calibrated:
        engine.calibration.active = True
        engine.calibration.started_t = 0.0
        engine.calibration.duration_s = calibrate_s
    while True:
        ok, frame = cam.read()
        if not ok:
            if cam.ended or cam.lost:
                break
            continue
        t = cam.media_time_s
        res = engine.process_frame(frame, t, wall=t)
        frames += 1
        for tr in res.transitions:
            if tr.kind == "ended":
                predicted.append(Episode(tr.event.event_type.value, tr.event.start_t, tr.event.last_active_t))
    for tr in engine.alerts.close_all(t):
        predicted.append(Episode(tr.event.event_type.value, tr.event.start_t, tr.event.last_active_t))
    elapsed = time.perf_counter() - wall0
    cam.release()
    engine.shutdown()
    return {"predicted": predicted, "frames": frames, "duration_s": t,
            "processing_fps": round(frames / elapsed, 1) if elapsed > 0 else None,
            "calibration": engine.baseline, "calibration_message": engine.calibration.message}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--labels", type=Path, help="ground-truth CSV (omit to just list detections)")
    ap.add_argument("--calibrate", type=float, default=0.0, help="use the first N seconds as calibration")
    ap.add_argument("--tolerance", type=float, default=1.0)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()

    run = run_video(a.video, a.calibrate)
    # Detections during the calibration period are not scored.
    run["predicted"] = [p for p in run["predicted"] if p.start >= a.calibrate]
    report = {
        "video": str(a.video),
        "frames": run["frames"],
        "video_duration_s": round(run["duration_s"], 1),
        "processing_fps": run["processing_fps"],
        "calibration": run["calibration"],
        "detections": [vars(e) | {"start": round(e.start, 2), "end": round(e.end, 2)} for e in run["predicted"]],
    }
    if a.labels:
        truth = load_labels(a.labels)
        # Ignore labels that fall inside the calibration period.
        truth = [g for g in truth if g.start >= a.calibrate]
        report["metrics"] = match_events(run["predicted"], truth, a.tolerance, run["duration_s"])
    text = json.dumps(report, indent=2)
    print(text)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text)
        print(f"\nSaved {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
