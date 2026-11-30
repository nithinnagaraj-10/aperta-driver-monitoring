"""
main.py - Application entry point.

    python main.py                      # web dashboard at http://127.0.0.1:8000
    python main.py --headless           # simple OpenCV window, press Q to quit
    python main.py --headless --source data/test_video.mp4
    python main.py --check              # environment / camera / model self-check
"""
from __future__ import annotations

import argparse
import logging
import platform
import sys
import threading
import webbrowser

from config import AppConfig, DATA_DIR, PROJECT_ROOT


def setup_logging(level: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(DATA_DIR / "app.log", encoding="utf-8")],
    )
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def self_check(cfg: AppConfig) -> int:
    """Print what works and what does not - useful before a demo."""
    from pathlib import Path
    print(f"Python      : {sys.version.split()[0]} on {platform.system()} {platform.machine()}")
    problems = 0
    for mod in ("numpy", "cv2", "mediapipe", "flask", "reportlab", "matplotlib"):
        optional = mod in ("reportlab", "matplotlib")
        try:
            m = __import__(mod)
            print(f"{mod:<12}: OK {getattr(m, '__version__', '')}")
        except ImportError as exc:
            print(f"{mod:<12}: MISSING ({exc})" + (" - PDF reports disabled" if optional else ""))
            problems += 0 if optional else 1
    from notifiers import build_channels
    for ch in build_channels(cfg.emergency.ntfy_server, cfg.emergency.webhook_url):
        print(f"alert {ch.name:<6}: {ch.status()}")
    for label, path in (("face model", cfg.face.model_path), ("phone model", cfg.phone.model_path)):
        ok = Path(path).is_file()
        print(f"{label:<12}: {'OK' if ok else 'MISSING - run python scripts/download_models.py'} ({path})")
        problems += 0 if ok or label == "phone model" else 1
    from camera import Camera, CameraUnavailableError
    try:
        with Camera(cfg.camera.source, cfg.camera.width, cfg.camera.height) as cam:
            ok, frame = False, None
            for _ in range(20):          # some webcams need a few frames to warm up
                ok, frame = cam.read()
                if ok:
                    break
            print(f"camera      : {'OK ' + str(frame.shape[1]) + 'x' + str(frame.shape[0]) if ok else 'opened but no frames'}")
            problems += 0 if ok else 1
    except CameraUnavailableError as exc:
        print(f"camera      : FAILED - {exc}")
        problems += 1
    print("\nAll checks passed." if problems == 0 else f"\n{problems} problem(s) found.")
    return 0 if problems == 0 else 1


def run_headless(cfg: AppConfig, source: str, driver: str) -> int:
    import cv2
    from camera import CameraUnavailableError
    from engine import MonitoringEngine
    from logger import EventLogger

    logger = EventLogger(cfg.storage.db_path)
    engine = MonitoringEngine(cfg, logger)
    cfg.alerts.server_audio = True     # no browser in this mode, so beep locally
    if engine.face_model_error:
        print(f"WARNING: {engine.face_model_error}\nRunning camera-only (no detection).")
    window = "Driver Monitor (press Q to quit, C to calibrate, A to acknowledge)"

    def on_frame(img, status):
        cv2.imshow(window, img)
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), ord("Q"), 27):
            engine.request_stop()
        elif key in (ord("c"), ord("C")):
            try:
                engine.request_calibration()
                print("Calibrating: look straight ahead with eyes open for 4 seconds...")
            except RuntimeError as exc:
                print(exc)
        elif key in (ord("a"), ord("A")):
            engine.acknowledge()

    try:
        engine.start_session(source, driver, background=False, on_frame=on_frame)
    except CameraUnavailableError as exc:
        print(f"ERROR: {exc}")
        return 2
    except KeyboardInterrupt:
        engine.request_stop()
    finally:
        engine.shutdown()
        logger.close()
        cv2.destroyAllWindows()
        for _ in range(5):              # lets macOS actually close the window
            cv2.waitKey(1)
    print(f"Session saved to {cfg.storage.db_path}")
    return 0


def run_web(cfg: AppConfig, open_browser: bool) -> int:
    from dashboard import create_app
    from engine import MonitoringEngine
    from logger import EventLogger

    logger = EventLogger(cfg.storage.db_path)
    engine = MonitoringEngine(cfg, logger)
    app = create_app(engine, cfg)
    if cfg.privacy.retention_days:
        from privacy import apply_retention
        removed = apply_retention(engine, cfg.privacy.retention_days)
        if removed:
            print(f"  Retention: deleted {removed} session(s) older than {cfg.privacy.retention_days} days")
    url = f"http://{cfg.server.host}:{cfg.server.port}"
    print(f"\n  Driver Monitoring dashboard: {url}\n  Press Ctrl+C to stop.\n")
    if engine.face_model_error:
        print(f"  WARNING: {engine.face_model_error}\n")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        app.run(host=cfg.server.host, port=cfg.server.port, threaded=True, use_reloader=False)
    except KeyboardInterrupt:
        pass
    finally:
        engine.shutdown()          # stops the loop, closes events, releases camera and audio
        logger.close()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Driver Drowsiness and Distraction Detection System")
    p.add_argument("--headless", action="store_true", help="OpenCV window instead of the web dashboard")
    p.add_argument("--check", action="store_true", help="run the environment self-check and exit")
    p.add_argument("--source", help="camera index (0, 1, ...) or path to a video file")
    p.add_argument("--driver", default="Driver", help="label stored with the session (headless mode)")
    p.add_argument("--host", help="web server host (default 127.0.0.1)")
    p.add_argument("--port", type=int, help="web server port (default 8000)")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args(argv)

    setup_logging(args.log_level)
    from notifiers import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")          # SMTP / Twilio secrets for emergency alerts (optional)
    cfg = AppConfig.load()
    if args.source is not None:
        cfg.camera.source = args.source
    if args.host:
        cfg.server.host = args.host
    if args.port:
        cfg.server.port = args.port

    if args.check:
        return self_check(cfg)
    if args.headless:
        return run_headless(cfg, cfg.camera.source, args.driver)
    return run_web(cfg, not args.no_browser)


if __name__ == "__main__":
    sys.exit(main())
