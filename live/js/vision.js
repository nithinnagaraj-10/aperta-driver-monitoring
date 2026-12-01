// vision.js - MediaPipe in the browser. Everything runs on this device; no frame
// is ever uploaded. The runtime and both models are served by this site itself.
import { FaceLandmarker, FilesetResolver, ObjectDetector } from "../vendor/vision_bundle.mjs";
import { measureFace, poseFromMatrix } from "./core.js";

export class Vision {
  constructor() { this.face = null; this.phone = null; this.lastTs = -1; this.frame = 0; this.delegate = "GPU"; }

  async load(onProgress = () => {}) {
    onProgress("Loading vision runtime…");
    const files = await FilesetResolver.forVisionTasks(new URL("../vendor/wasm", import.meta.url).href);
    const make = async (delegate) => {
      onProgress(`Loading face model (${delegate})…`);
      const face = await FaceLandmarker.createFromOptions(files, {
        baseOptions: { modelAssetPath: new URL("../models/face_landmarker.task", import.meta.url).href, delegate },
        runningMode: "VIDEO", numFaces: 1, outputFaceBlendshapes: true, outputFacialTransformationMatrixes: true,
        minFaceDetectionConfidence: 0.5, minFacePresenceConfidence: 0.5, minTrackingConfidence: 0.5,
      });
      onProgress(`Loading phone model (${delegate})…`);
      let phone = null;
      try {
        phone = await ObjectDetector.createFromOptions(files, {
          baseOptions: { modelAssetPath: new URL("../models/efficientdet_lite0.tflite", import.meta.url).href, delegate },
          runningMode: "VIDEO", scoreThreshold: 0.3, maxResults: 5, categoryAllowlist: ["cell phone", "person"],
        });
      } catch (e) { console.warn("Phone detector unavailable:", e); }
      return { face, phone };
    };
    try {
      Object.assign(this, await make("GPU"));
    } catch (e) {                                   // no WebGL2 / blocked GPU: fall back to CPU
      console.warn("GPU delegate failed, using CPU:", e);
      this.delegate = "CPU";
      Object.assign(this, await make("CPU"));
    }
    onProgress("");
    return this;
  }

  /** Analyse one frame of a <video>. Returns { face, pose, landmarks, phoneRan, phoneScore, phoneBox }. */
  analyse(video, nowMs) {
    const ts = Math.max(Math.round(nowMs), this.lastTs + 1);    // MediaPipe needs strictly increasing time
    this.lastTs = ts;
    const w = video.videoWidth, h = video.videoHeight;
    const out = { face: null, pose: null, landmarks: null, phoneRan: false, phoneScore: null, phoneBox: null, personScore: null, w, h };
    if (!w || !h) return out;
    let res;
    try { res = this.face.detectForVideo(video, ts); } catch (e) { console.warn(e); return out; }
    if (res && res.faceLandmarks && res.faceLandmarks.length) {
      const px = res.faceLandmarks[0].map((p) => [p.x * w, p.y * h]);
      const m = measureFace(px);
      if (m) {
        const bs = res.faceBlendshapes && res.faceBlendshapes[0] ? res.faceBlendshapes[0].categories : [];
        const score = (name) => { const c = bs.find((x) => x.categoryName === name); return c ? c.score : null; };
        m.blinkLeft = score("eyeBlinkLeft"); m.blinkRight = score("eyeBlinkRight");
        out.face = m;
        out.landmarks = px;
        const mat = res.facialTransformationMatrixes && res.facialTransformationMatrixes[0];
        out.pose = mat ? poseFromMatrix(mat.data) : null;
      }
    }
    this.frame++;
    if (this.phone && this.frame % 3 === 0) {           // object detection is the slowest stage
      out.phoneRan = true;
      try {
        const det = this.phone.detectForVideo(video, ts);
        let best = null, person = 0;                   // the same detector also tells us whether someone is in the seat
        for (const d of det.detections || []) {
          const c = d.categories && d.categories[0];
          if (!c) continue;
          if (c.categoryName === "person") { person = Math.max(person, c.score); continue; }
          if (!best || c.score > best.score) best = { score: c.score, box: d.boundingBox };
        }
        out.personScore = person;
        out.phoneScore = best ? best.score : 0;
        out.phoneBox = best ? best.box : null;
      } catch (e) { console.warn(e); out.phoneScore = 0; }
    }
    return out;
  }

  close() { try { this.face && this.face.close(); this.phone && this.phone.close(); } catch { /* ignore */ } }
}
