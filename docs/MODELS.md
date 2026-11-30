# Pretrained models

Both models run locally on the CPU through the MediaPipe Tasks API. No GPU,
cloud service or API key is needed. They are **not** included in the zip/repo
(binary files); `python scripts/download_models.py` fetches them into `models/`.

| File | Purpose | Source | Required |
|---|---|---|---|
| `face_landmarker.task` | Face detection (BlazeFace short-range) + 478-point Face Mesh V2 + blendshapes | https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task | Yes — without it the app runs camera-only and makes no detections |
| `efficientdet_lite0.tflite` | Object detection, 80 COCO classes; only `cell phone` is used | https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float16/latest/efficientdet_lite0.tflite | No — phone detection is reported as unavailable |

Documentation pages (checked October 2026):

* Face Landmarker — https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker
* Object Detector — https://ai.google.dev/edge/mediapipe/solutions/vision/object_detector
* COCO label map — https://storage.googleapis.com/mediapipe-tasks/object_detector/labelmap.txt

## Licences and model cards

* The MediaPipe framework is released under the **Apache License 2.0**.
* Google publishes model cards for the face models:
  [BlazeFace short range](https://storage.googleapis.com/mediapipe-assets/MediaPipe%20BlazeFace%20Model%20Card%20(Short%20Range).pdf),
  [Face Mesh V2](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20MediaPipe%20Face%20Mesh%20V2.pdf),
  [Blendshape V2](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20Blendshape%20V2.pdf).
  Read the model cards for intended use, limitations and fairness evaluation
  before quoting them in the report — the documentation pages themselves do not
  state a separate model licence.
* EfficientDet-Lite0 is trained on COCO; the COCO annotations are published
  under CC BY 4.0, while the images carry their own Flickr licences.

## API note — why the Tasks API

Recent MediaPipe releases no longer include the legacy `mp.solutions.face_mesh`
API used by most tutorials (verified while building: `mediapipe 0.10.32` has no
`mp.solutions` attribute).
This project therefore uses `mediapipe.tasks.python.vision.FaceLandmarker` in
`VIDEO` mode, which needs strictly increasing timestamps — `face_landmarks.py`
enforces that.

## Why not YOLO for phones?

Ultralytics YOLO models detect phones well, but they are AGPL-3.0 licensed and
pull in PyTorch (~1 GB). EfficientDet-Lite0 reuses the MediaPipe dependency that
is already installed, which keeps setup small for a student laptop. If phone
recall is too low in your tests, a YOLO detector can be swapped in behind the
same `PhoneDetector.detect()` interface.
