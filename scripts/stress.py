"""Load / soak test against a real HTTP server with the real models.

Starts Aperta on a spare port with a throw-away data folder (your real data
is never touched), plays a looping synthetic face video in real time, then
for DURATION seconds:

  * N_SSE clients follow /api/stream and check every message is strict JSON
  * N_VIDEO clients pull /video_feed (MJPEG)
  * N_API clients hammer the JSON API, start/stop sessions, post GPS fixes
  * clients disconnect abruptly and reconnect

and reports errors, latency, memory and thread growth. Exit code 1 on any
failure.

    python scripts/stress.py            # 90 s
    python scripts/stress.py 600        # 10-minute soak
"""
from __future__ import annotations

import ctypes
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
import logging  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)     # keep the per-request access log quiet

from config import AppConfig  # noqa: E402
from dashboard import create_app  # noqa: E402
from engine import MonitoringEngine  # noqa: E402
from logger import EventLogger  # noqa: E402

DURATION = float(sys.argv[1]) if len(sys.argv) > 1 else 90.0
N_SSE, N_VIDEO, N_API = 12, 6, 16


def rss_mb() -> float:
    if os.name != "nt":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + \
                   [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    c = PMC()
    c.cb = ctypes.sizeof(PMC)
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.GetCurrentProcess.restype = ctypes.c_void_p            # a 64-bit handle; default int truncates it
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        return float("nan")
    return c.WorkingSetSize / 1e6


def face_video(path: Path, seconds=20, fps=15):
    w, h = 640, 480
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))
    for i in range(seconds * fps):
        f = np.full((h, w, 3), 170, np.uint8)
        cx = w // 2 + int(60 * np.sin(i / 9))
        cv2.ellipse(f, (cx, h // 2), (110, 150), 0, 0, 360, (150, 170, 210), -1)
        eye_h = 2 if (i // 20) % 3 == 0 else 14
        for dx in (-45, 45):
            cv2.ellipse(f, (cx + dx, h // 2 - 40), (22, eye_h), 0, 0, 360, (40, 40, 40), -1)
        vw.write(f)
    vw.release()


def strict_json(s: str):
    def bad(c):
        raise ValueError(f"non-standard JSON constant {c}")
    return json.loads(s, parse_constant=bad)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="aperta-stress-"))
    video = tmp / "face.avi"
    face_video(video)
    cfg = AppConfig()
    cfg.camera.realtime_video = True
    cfg.storage.incidents_dir = str(tmp / "incidents")
    cfg.storage.contacts_file = str(tmp / "contacts.json")
    cfg.storage.profiles_file = str(tmp / "profiles.json")
    cfg.emergency.ntfy_server = "http://127.0.0.1:9"     # never alert a real person
    cfg.emergency.webhook_url = ""
    logger = EventLogger(str(tmp / "stress.db"))
    eng = MonitoringEngine(cfg, logger)
    if eng.face_detector is None:
        print("FAIL: real face model did not load")
        return 1
    app = create_app(eng, cfg, settings_path=tmp / "settings.json", upload_dir=tmp / "uploads")
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    srv = make_server("127.0.0.1", port, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    time.sleep(0.5)

    errors, lat, counts = [], [], {"sse": 0, "frames": 0, "api": 0, "reconnects": 0}
    lock = threading.Lock()
    stop_at = time.time() + DURATION

    def err(msg):
        with lock:
            errors.append(msg)

    def req(method, path, body=None, timeout=20):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(base + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"} if data else {})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                payload = resp.read()
                code = resp.status
        except urllib.error.HTTPError as e:
            payload, code = e.read(), e.code
        with lock:
            lat.append(time.perf_counter() - t0)
            counts["api"] += 1
        if code >= 500:
            err(f"{method} {path} -> {code}: {payload[:150]!r}")
        return code, payload

    def sse_client():
        while time.time() < stop_at:
            try:
                with urllib.request.urlopen(base + "/api/stream", timeout=15) as resp:
                    life = time.time() + random.uniform(2, 15)     # drop the connection abruptly
                    for raw in resp:
                        line = raw.decode("utf-8").strip()
                        if line.startswith("data: "):
                            try:
                                strict_json(line[6:])
                            except ValueError as e:
                                err(f"SSE bad JSON: {e}: {line[:120]}")
                            with lock:
                                counts["sse"] += 1
                        if time.time() > life or time.time() > stop_at:
                            break
                with lock:
                    counts["reconnects"] += 1
            except Exception as e:  # noqa: BLE001
                err(f"SSE {type(e).__name__}: {e}")
                time.sleep(0.5)

    def video_client():
        while time.time() < stop_at:
            try:
                with urllib.request.urlopen(base + "/video_feed", timeout=15) as resp:
                    life = time.time() + random.uniform(2, 10)
                    buf = b""
                    while time.time() < min(life, stop_at):
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        buf += chunk
                        while b"\xff\xd9" in buf:
                            i = buf.index(b"\xff\xd9")
                            frame, buf = buf[:i + 2], buf[i + 2:]
                            s = frame.find(b"\xff\xd8")
                            if s >= 0:
                                img = cv2.imdecode(np.frombuffer(frame[s:], np.uint8), cv2.IMREAD_COLOR)
                                if img is None:
                                    err("video_feed: undecodable JPEG")
                                with lock:
                                    counts["frames"] += 1
            except Exception as e:  # noqa: BLE001
                err(f"video {type(e).__name__}: {e}")
                time.sleep(0.5)

    def api_client(n):
        paths = ["/api/status", "/api/health", "/api/sessions", "/api/emergency", "/api/analytics",
                 "/api/privacy", "/api/settings", "/api/events?limit=200", "/api/profiles", "/api/lab/scenarios"]
        while time.time() < stop_at:
            try:
                roll = random.random()
                if n == 0 and roll < 0.05:
                    req("POST", "/api/session/stop")
                    req("POST", "/api/session/start", {"source": str(video), "driver": "Stress"})
                elif n == 1 and roll < 0.2:
                    req("POST", "/api/location", {"lat": 12.97 + random.random() / 100, "lon": 77.59,
                                                  "accuracy": 8, "speed": random.uniform(0, 30)})
                elif n == 2 and roll < 0.05:
                    req("POST", "/api/alarm/ack")
                elif n == 3 and roll < 0.03:
                    sid = random.randint(1, 5)
                    req("GET", f"/api/sessions/{sid}/review")
                else:
                    code, payload = req("GET", random.choice(paths))
                    if code == 200 and payload[:1] in (b"{", b"["):
                        try:
                            strict_json(payload.decode())
                        except ValueError as e:
                            err(f"API bad JSON: {e}")
            except Exception as e:  # noqa: BLE001
                err(f"api {type(e).__name__}: {e}")

    code, _ = req("POST", "/api/session/start", {"source": str(video), "driver": "Stress"})
    if code != 200:
        print("FAIL: could not start session")
        return 1
    time.sleep(3)
    threads_before, mem_before = threading.active_count(), rss_mb()
    workers = ([threading.Thread(target=sse_client, daemon=True) for _ in range(N_SSE)]
               + [threading.Thread(target=video_client, daemon=True) for _ in range(N_VIDEO)]
               + [threading.Thread(target=api_client, args=(i,), daemon=True) for i in range(N_API)])
    print(f"Stressing {base} for {DURATION:.0f}s with {len(workers)} clients "
          f"(RSS {mem_before:.0f} MB, {threads_before} threads)...")
    mem_samples = []
    for w in workers:
        w.start()
    while time.time() < stop_at:
        time.sleep(5)
        mem_samples.append(rss_mb())
        st = eng.get_status()
        print(f"  t+{DURATION - (stop_at - time.time()):5.0f}s  RSS {mem_samples[-1]:6.0f} MB  "
              f"threads {threading.active_count():3d}  api {counts['api']:6d}  sse {counts['sse']:6d}  "
              f"frames {counts['frames']:6d}  errors {len(errors)}  running={st.get('running')}")
    for w in workers:
        w.join(25)
    hung = sum(w.is_alive() for w in workers)
    req("POST", "/api/session/stop")
    time.sleep(4)        # let server-side generator threads notice the closed sockets
    threads_after, mem_after = threading.active_count(), rss_mb()

    # after the storm the app must still do a full normal cycle
    ok_cycle = req("POST", "/api/session/start", {"source": str(video), "driver": "After"})[0] == 200
    time.sleep(2)
    ok_cycle &= req("POST", "/api/session/stop")[0] == 200
    sessions = json.loads(req("GET", "/api/sessions")[1])
    sid = (sessions.get("sessions", sessions) if isinstance(sessions, dict) else sessions)[0]["id"]
    pdf_code, pdf = req("GET", f"/api/sessions/{sid}/report.pdf", timeout=120)
    ok_cycle &= pdf_code == 200 and pdf.startswith(b"%PDF")

    srv.shutdown()
    eng.shutdown()
    logger.close()

    lat.sort()
    p95 = lat[int(len(lat) * 0.95)] * 1000 if lat else 0
    growth = (mem_samples[-1] - mem_samples[len(mem_samples) // 3]) if len(mem_samples) > 3 else 0
    print("\nRESULTS")
    print(f"  requests {counts['api']}, SSE messages {counts['sse']}, video frames {counts['frames']}, "
          f"reconnects {counts['reconnects']}")
    print(f"  API latency p95 {p95:.0f} ms, max {lat[-1] * 1000 if lat else 0:.0f} ms")
    print(f"  memory {mem_before:.0f} -> {mem_after:.0f} MB (growth over last 2/3 of run: {growth:+.0f} MB)")
    print(f"  threads {threads_before} -> {threads_after} (hung clients: {hung})")
    print(f"  post-storm start/stop/PDF cycle: {'ok' if ok_cycle else 'FAILED'}")
    print(f"  errors: {len(errors)}")
    for e in errors[:15]:
        print("   -", e)

    failed = bool(errors) or hung or not ok_cycle or threads_after > threads_before + 6 or growth > 150
    print("\nFAIL" if failed else "\nPASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
