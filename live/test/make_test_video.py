"""Builds live/test/drive_test.webm: a drawn face that MediaPipe tracks, scripted as
10 s eyes open -> 7 s eyes shut -> 5 s open -> 5 s face gone -> 6 s open.
Used to drive the browser app end-to-end without a webcam."""
import sys
from pathlib import Path

import cv2
import numpy as np

W, H, FPS = 640, 480, 15
OUT = Path(__file__).with_name("drive_test.webm")


def face(eyes_open=True, show=True):
    f = np.full((H, W, 3), (90, 110, 130), np.uint8)
    if not show:
        return f
    cx, cy = W // 2, H // 2
    skin = (140, 170, 215)
    cv2.ellipse(f, (cx, cy), (115, 155), 0, 0, 360, skin, -1)
    cv2.ellipse(f, (cx, cy - 120), (120, 70), 0, 180, 360, (30, 30, 40), -1)
    for dx in (-48, 48):
        if eyes_open:
            cv2.ellipse(f, (cx + dx, cy - 30), (26, 14), 0, 0, 360, (245, 245, 245), -1)
            cv2.circle(f, (cx + dx, cy - 30), 9, (60, 40, 30), -1)
            cv2.circle(f, (cx + dx, cy - 30), 4, (10, 10, 10), -1)
            cv2.ellipse(f, (cx + dx, cy - 30), (26, 14), 0, 0, 360, (40, 40, 40), 2)
        else:
            cv2.ellipse(f, (cx + dx, cy - 28), (26, 6), 0, 0, 180, (40, 40, 40), 2)   # closed lid curve
        cv2.line(f, (cx + dx - 28, cy - 58), (cx + dx + 28, cy - 62), (40, 40, 50), 5)
    cv2.line(f, (cx, cy - 20), (cx - 8, cy + 25), (110, 140, 190), 3)
    cv2.ellipse(f, (cx, cy + 65), (40, 10), 0, 0, 180, (70, 70, 160), 4)
    return f


def main():
    script = [(10, True, True), (7, False, True), (5, True, True), (5, True, False), (6, True, True)]
    vw = cv2.VideoWriter(str(OUT), cv2.VideoWriter_fourcc(*"vp09"), FPS, (W, H))
    if not vw.isOpened():
        sys.exit("VP8 encoder not available in this OpenCV build")
    for secs, eyes, show in script:
        for _ in range(secs * FPS):
            vw.write(face(eyes, show))
    vw.release()
    print(OUT, OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from face_landmarks import FaceLandmarkDetector
        det = FaceLandmarkDetector(str(Path(__file__).resolve().parents[2] / "models" / "face_landmarker.task"))
        for name, img in [("open", face(True)), ("closed", face(False))]:
            m = det.detect(img, 0)
            print(name, None if m is None else (round(m.ear, 3), m.blink_left and round(m.blink_left, 2)))
    else:
        main()
