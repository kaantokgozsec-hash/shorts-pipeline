"""Scene-aware virtual-camera reframe engine for 9:16 vertical shorts.

This replaces the old per-frame OpenCV EMA cropper, which produced three
classes of visible glitches:

  1. **Snapping** — the exponential moving average lagged behind every camera
     cut, so the window slowly panned across the whole frame after a new shot.
  2. **Jitter** — the EMA chased noisy BlazeFace boxes frame by frame and the
     integer crop offset stair-stepped, which reads as a shaky/wobbly zoom.
  3. **Nonsense framing on non-talking-head footage** — animations, slide
     decks, gameplay and screen recordings have no reliable face, so the old
     fallback drifted the window to a random 9:16 slice of the action.

The approach here mirrors what the best open-source clippers do (OpenShorts,
PySceneDetect, One-Euro filtering):

  * **Detect shots**, not frames. Scene cuts are found from frame histograms;
    every scene is framed independently.
  * **A virtual camera with a safe zone**, not an EMA. The window is still
    until the subject leaves a dead zone, then it pans at a constant, human
    speed and *cuts* (snaps) on scene changes — which is exactly how an editor
    would frame it.
  * **Sticky speaker tracking** with a switch cooldown so two faces don't fight
    over the frame.
  * **Per-scene layout choice**: `TRACK` (face-aware crop) or `GENERAL`
    (blurred-background fit) for shots with no usable subject.
  * **Deliberate punch-ins** on loud beats for the "edited" feel, never a
    continuous auto-zoom.
  * **One native FFmpeg render**: the camera path is written as `sendcmd`
    crop commands and FFmpeg decodes → crops → scales → encodes once. No
    lossy OpenCV `mp4v` intermediate, no raw-frame piping.

Everything is defensive: any failure in analysis falls back to a stable
centred crop so a job never dies because a model hiccuped.
"""

from __future__ import annotations

import atexit
import math
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# --------------------------------------------------------------------------- #
# Tunables (env-overridable so behaviour can be changed without a code edit)
# --------------------------------------------------------------------------- #

ANALYSIS_MAX_WIDTH = int(os.getenv("REFRAME_ANALYSIS_WIDTH", "640"))
DELIVERY_MIN_WIDTH = int(os.getenv("REFRAME_DELIVERY_WIDTH", "1080"))
DETECT_STRIDE = max(int(os.getenv("REFRAME_DETECT_STRIDE", "4")), 1)
SCENE_CUT_RESET = os.getenv("REFRAME_SCENE_RESET", "1") != "0"

# Virtual camera
SAFE_ZONE_RATIO = float(os.getenv("REFRAME_SAFE_ZONE", "0.22"))
SLOW_PAN_PX = float(os.getenv("REFRAME_SLOW_PAN", "4.0"))
FAST_PAN_PX = float(os.getenv("REFRAME_FAST_PAN", "14.0"))
FAST_PAN_TRIGGER = 0.5          # pan fast when the error exceeds 50% of crop width
JUMP_CONFIRM_FRAMES = max(int(os.getenv("REFRAME_JUMP_CONFIRM", "4")), 1)

# Speaker tracker
TRACK_MATCH_DIST_RATIO = float(os.getenv("REFRAME_MATCH_DIST", "0.18"))
TRACK_MEMORY_FRAMES = 30
TRACK_DECAY = 0.85
TRACK_STICKY = 3.0
TRACK_SWITCH_COOLDOWN = int(os.getenv("REFRAME_SWITCH_COOLDOWN", "30"))

# Scene detection
SCENE_CUT_THRESHOLD = float(os.getenv("REFRAME_SCENE_THRESHOLD", "0.42"))
SCENE_MIN_SECONDS = float(os.getenv("REFRAME_SCENE_MIN", "0.7"))
SCENE_SAMPLE_SIDE = 160

# Layout
GENERAL_CONTENT_HEIGHT_RATIO = float(os.getenv("REFRAME_GENERAL_HEIGHT", "0.42"))
BLUR_SIGMA = float(os.getenv("REFRAME_BLUR_SIGMA", "22"))
# Default framing mode: auto | track | general | wide | center
LAYOUT_MODE = os.getenv("REFRAME_LAYOUT", "auto").strip().lower()

# Content classifier thresholds (see classify_scenes)
SCENE_MIN_TRACK_SECONDS = float(os.getenv("REFRAME_MIN_TRACK_SECONDS", "1.3"))
FACE_RATIO_MIN = float(os.getenv("REFRAME_FACE_RATIO_MIN", "0.45"))
FACE_AREA_MIN = float(os.getenv("REFRAME_FACE_AREA_MIN", "0.030"))
FACE_STD_MAX = float(os.getenv("REFRAME_FACE_STD_MAX", "0.18"))
FACE_MOTION_MAX = float(os.getenv("REFRAME_FACE_MOTION_MAX", "1.8"))
EDGE_REL_GRAPHICS = float(os.getenv("REFRAME_EDGE_REL_GRAPHICS", "1.18"))

# Punch-in (beats)
PUNCH_IN = os.getenv("REFRAME_PUNCH_IN", "1") != "0"
PUNCH_MAX_ZOOM = float(os.getenv("REFRAME_PUNCH_ZOOM", "1.10"))
PUNCH_RISE = 0.28
PUNCH_HOLD = 1.20
PUNCH_FALL = 0.60
PUNCH_MIN_GAP = float(os.getenv("REFRAME_PUNCH_GAP", "12.0"))
PUNCH_PROMINENCE = float(os.getenv("REFRAME_PUNCH_PROMINENCE", "0.6"))
PUNCH_WINDOW = 0.2

CRF = os.getenv("REFRAME_CRF", "18")
PRESET = os.getenv("REFRAME_PRESET", "veryfast")


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #

def parse_ratio(aspect_ratio: str) -> float:
    """'9:16' -> 0.5625, '1:1' -> 1.0, '4:5' -> 0.8."""
    try:
        w, h = aspect_ratio.split(":")
        return float(w) / float(h)
    except Exception:
        return 9.0 / 16.0


def _even(x: float) -> int:
    v = int(round(x))
    return v - (v % 2)


def _run(cmd: List[str], cwd: Optional[str] = None, timeout: int = 3600) -> None:
    subprocess.run(
        cmd, check=True, cwd=cwd, timeout=timeout,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )


def probe_video(path: str) -> Tuple[int, int, float, int]:
    """Return (width, height, fps, frame_count) using OpenCV + ffprobe."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {path}")
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    cap.release()
    if fps <= 0 or not math.isfinite(fps):
        fps = 30.0
    return w, h, fps, n


def delivery_size(orig_w: int, orig_h: int, ratio: float) -> Tuple[int, int]:
    """Largest crop the source allows, upscaled to the 1080-wide delivery floor."""
    out_h = orig_h
    out_w = int(round(out_h * ratio))
    if out_w > orig_w:
        out_w = orig_w
        out_h = int(round(out_w / ratio))
    if out_w < DELIVERY_MIN_WIDTH:
        out_w = DELIVERY_MIN_WIDTH
        out_h = int(round(out_w / ratio))
    return _even(out_w), _even(out_h)


def source_already_fits(orig_w: int, orig_h: int, ratio: float, tol: float = 0.02) -> bool:
    """True when the source is already at (or narrower than) the target aspect."""
    return (orig_w / float(orig_h)) <= ratio * (1 + tol)


# --------------------------------------------------------------------------- #
# Scene detection (histogram-based, no PySceneDetect dependency)
# --------------------------------------------------------------------------- #

def _hist_signature(frame_bgr: np.ndarray) -> np.ndarray:
    small = cv2.resize(frame_bgr, (SCENE_SAMPLE_SIDE, SCENE_SAMPLE_SIDE), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
    cv2.normalize(hist, hist)
    return hist


def _hist_distance(a: np.ndarray, b: np.ndarray) -> float:
    # Bhattacharyya distance: 0 = identical, 1 = disjoint.
    return float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


def scenes_from_signatures(signatures: Sequence[np.ndarray], fps: float, n_frames: int,
                           threshold: float = SCENE_CUT_THRESHOLD,
                           min_seconds: float = SCENE_MIN_SECONDS) -> List[Tuple[int, int]]:
    """Turn per-frame histograms into merged (start, end) frame ranges."""
    if n_frames <= 0:
        return [(0, 1)]
    cuts = [0]
    for i in range(1, len(signatures)):
        if _hist_distance(signatures[i], signatures[i - 1]) >= threshold:
            cuts.append(i)
    cuts.append(n_frames)

    min_frames = max(1, int(round(min_seconds * fps)))
    bounds: List[Tuple[int, int]] = []
    for i in range(len(cuts) - 1):
        s, e = cuts[i], cuts[i + 1]
        if e <= s:
            continue
        if bounds and (e - s) < min_frames:
            bounds[-1] = (bounds[-1][0], e)          # absorb short scene into previous
        else:
            bounds.append((s, e))
    if len(bounds) > 1 and (bounds[0][1] - bounds[0][0]) < min_frames:
        bounds[1] = (bounds[0][0], bounds[1][1])
        bounds.pop(0)
    return bounds or [(0, max(1, n_frames))]


# --------------------------------------------------------------------------- #
# Virtual camera
# --------------------------------------------------------------------------- #

class SmoothedCameraman:
    """Safe-zone virtual camera: still until the subject leaves the dead zone,
    then pan at a constant speed; snap on `force_snap` / scene start."""

    def __init__(self, orig_w: int, orig_h: int, ratio: float,
                 safe_zone_ratio: Optional[float] = None):
        self.orig_w = float(orig_w)
        self.orig_h = float(orig_h)
        # Crop window (never taller than the source).
        crop_h = float(orig_h)
        crop_w = crop_h * ratio
        if crop_w > orig_w:
            crop_w = float(orig_w)
            crop_h = crop_w / ratio
        self.crop_w = float(crop_w)
        self.crop_h = float(crop_h)

        self.current_cx = self.orig_w / 2.0
        self.target_cx = self.orig_w / 2.0
        ratio_zone = SAFE_ZONE_RATIO if safe_zone_ratio is None else float(safe_zone_ratio)
        self.safe_radius = self.crop_w * max(0.05, min(0.6, ratio_zone))

        self._pending_target: Optional[float] = None
        self._pending_count = 0
        self._snap_pending = False

    def begin_scene(self) -> None:
        self._pending_target = None
        self._pending_count = 0
        self._snap_pending = True

    def update_target(self, center_x: float) -> None:
        if self._snap_pending:
            self._snap_pending = False
            self._pending_target = None
            self._pending_count = 0
            self.target_cx = center_x
            self.current_cx = center_x
            return

        if abs(center_x - self.target_cx) > self.safe_radius:
            # A big jump has to repeat before we trust it (kills one-frame
            # false detections without slowing real subject motion).
            if self._pending_target is not None and abs(center_x - self._pending_target) <= self.safe_radius:
                self._pending_count += 1
            else:
                self._pending_target = center_x
                self._pending_count = 1
            if self._pending_count < JUMP_CONFIRM_FRAMES:
                return
        self._pending_target = None
        self._pending_count = 0
        self.target_cx = center_x

    def _pan_speed(self) -> float:
        # Resolution-independent: scale the reference speed by crop width.
        scale = self.crop_w / 405.0
        diff = abs(self.target_cx - self.current_cx)
        base = FAST_PAN_PX if diff > self.crop_w * FAST_PAN_TRIGGER else SLOW_PAN_PX
        return max(1.0, base * scale)

    def step(self, force_snap: bool = False) -> float:
        """Advance one frame and return the crop centre x."""
        if force_snap:
            self.current_cx = self.target_cx
        else:
            diff = self.target_cx - self.current_cx
            if abs(diff) > self.safe_radius:
                direction = 1.0 if diff > 0 else -1.0
                step = min(self._pan_speed(), abs(diff))
                new_cx = self.current_cx + direction * step
                # never overshoot
                if (self.target_cx - new_cx) * diff < 0:
                    new_cx = self.target_cx
                self.current_cx = new_cx
        half = self.crop_w / 2.0
        return max(half, min(self.orig_w - half, self.current_cx))


class SpeakerTracker:
    """Sticky single-speaker selector with switch cooldown."""

    def __init__(self, match_dist_ratio: float = TRACK_MATCH_DIST_RATIO):
        self.match_dist_ratio = match_dist_ratio
        self.reset()

    def reset(self) -> None:
        self._faces: List[Dict] = []
        self._scores: Dict[int, float] = {}
        self._last_seen: Dict[int, int] = {}
        self._next_id = 0
        self.active_id: Optional[int] = None
        self._last_switch = -10 ** 9

    def get_target(self, candidates: Sequence[Dict], frame_number: int, orig_w: int) -> Optional[Tuple[float, float, float, float]]:
        """candidates: [{'box': [x, y, w, h], 'score': area}] -> chosen box or None."""
        match_dist = orig_w * self.match_dist_ratio

        # Match detections to known tracks (centre distance within 1s memory).
        for cand in candidates:
            bx, by, bw, bh = cand["box"]
            cx = bx + bw / 2.0
            best_id = None
            best_dist = match_dist
            for f in self._faces:
                if frame_number - f["last_frame"] > TRACK_MEMORY_FRAMES:
                    continue
                d = abs(cx - f["cx"])
                if d < best_dist:
                    best_dist = d
                    best_id = f["id"]
            if best_id is None:
                best_id = self._next_id
                self._next_id += 1
            self._faces = [f for f in self._faces if f["id"] != best_id
                           and frame_number - f["last_frame"] <= TRACK_MEMORY_FRAMES]
            self._faces.append({"id": best_id, "cx": cx, "box": list(cand["box"]),
                                "last_frame": frame_number})
            self._last_seen[best_id] = frame_number
            raw = float(cand.get("score", bw * bh)) / max(1.0, orig_w * orig_w * 0.05)
            self._scores[best_id] = self._scores.get(best_id, 0.0) * TRACK_DECAY + raw

        for pid in list(self._scores):
            self._scores[pid] *= TRACK_DECAY
            if self._scores[pid] < 0.1:
                self._scores.pop(pid, None)

        if not self._faces:
            return None

        def total(pid: int) -> float:
            s = self._scores.get(pid, 0.0)
            if pid == self.active_id:
                s *= TRACK_STICKY
            return s

        best = max(self._faces, key=lambda f: total(f["id"]))
        best_id = best["id"]

        if best_id == self.active_id:
            return tuple(best["box"])

        # Refuse to switch during the cooldown; keep showing the old speaker.
        if frame_number - self._last_switch < TRACK_SWITCH_COOLDOWN:
            for f in self._faces:
                if f["id"] == self.active_id:
                    return tuple(f["box"])
            return None

        self.active_id = best_id
        self._last_switch = frame_number
        return tuple(best["box"])


# --------------------------------------------------------------------------- #
# Face detection (MediaPipe Tasks BlazeFace, same model the project already ships)
# --------------------------------------------------------------------------- #

_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_detector/"
              "blaze_face_short_range/float16/1/blaze_face_short_range.tflite")
_MODEL_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "models", "blaze_face_short_range.tflite")


def ensure_model_exists() -> str:
    model_abs = os.path.abspath(_MODEL_PATH)
    os.makedirs(os.path.dirname(model_abs), exist_ok=True)
    if not os.path.exists(model_abs) or os.path.getsize(model_abs) == 0:
        import urllib.request
        print(f"[reframe] Downloading BlazeFace model to {model_abs}...", flush=True)
        urllib.request.urlretrieve(_MODEL_URL, model_abs)
    return model_abs


class FaceDetector:
    """Thin wrapper over a single shared MediaPipe graph.

    The TFLite/MediaPipe graph is native and **not thread-safe**, and building a
    new one per clip churned native memory. We create it once, serialise every
    call with a lock, and only close it at process exit.
    """

    def __init__(self, min_confidence: float = 0.45):
        self._detector, self._mp = _shared_detector(min_confidence)

    def detect(self, frame_bgr: np.ndarray) -> List[Dict]:
        detector, mp = self._detector, self._mp
        if detector is None:
            return []
        with _DETECT_LOCK:
            try:
                rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
                img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                res = detector.detect(img)
            except Exception:
                return []
            out: List[Dict] = []
            for det in res.detections or []:
                b = det.bounding_box
                out.append({"box": [b.origin_x, b.origin_y, b.width, b.height],
                            "score": float(b.width * b.height)})
            return out

    def close(self) -> None:
        # Shared across clips; closed once at exit instead.
        pass


_DETECT_LOCK = threading.RLock()
_SHARED_DETECTOR: Dict[str, object] = {"detector": None, "mp": None, "ready": False}


def _shared_detector(min_confidence: float = 0.45):
    """Create the shared BlazeFace detector once, under the lock."""
    with _DETECT_LOCK:
        if not _SHARED_DETECTOR["ready"]:
            _SHARED_DETECTOR["ready"] = True
            try:
                import mediapipe as mp
                model_file = ensure_model_exists()
                options = mp.tasks.vision.FaceDetectorOptions(
                    base_options=mp.tasks.BaseOptions(model_asset_path=model_file),
                    running_mode=mp.tasks.vision.RunningMode.IMAGE,
                    min_detection_confidence=min_confidence,
                )
                _SHARED_DETECTOR["mp"] = mp
                _SHARED_DETECTOR["detector"] = mp.tasks.vision.FaceDetector.create_from_options(options)
            except Exception as e:  # noqa: BLE001
                print(f"[reframe] Face detector unavailable ({e}); using motion fallback.", flush=True)
        return _SHARED_DETECTOR["detector"], _SHARED_DETECTOR["mp"]


def _shutdown_detector() -> None:
    with _DETECT_LOCK:
        det = _SHARED_DETECTOR.get("detector")
        if det is not None:
            try:
                det.close()
            except Exception:
                pass
        _SHARED_DETECTOR["detector"] = None
        _SHARED_DETECTOR["ready"] = False


atexit.register(_shutdown_detector)


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #

@dataclass
class FrameObservation:
    hist: np.ndarray
    box: Optional[Tuple[float, float, float, float]] = None  # (x, y, w, h) at full res
    faces: int = 0                       # simultaneous faces detected this frame
    motion: float = 0.0                  # mean |frame - prev| / 255
    edge: float = 0.0                    # Canny edge density (0..1)


# Scene layout strategies:
#   TRACK   - one stable, large, central face -> face-aware vertical crop
#   GENERAL - stable multi-face shot (panel/interview) -> blurred bed, side-cropped
#   WIDE    - graphics / animation / screen / action montage -> show the WHOLE frame
#             over a blurred bed (nothing important is cropped away)
SCENE_STRATEGIES = ("TRACK", "GENERAL", "WIDE")


@dataclass
class MediaAnalysis:
    fps: float
    orig_w: int
    orig_h: int
    n_frames: int
    scenes: List[Tuple[int, int]] = field(default_factory=list)
    strategies: List[str] = field(default_factory=list)
    observations: List[FrameObservation] = field(default_factory=list)


def _normalise_layout(mode: Optional[str]) -> str:
    m = (mode or "auto").strip().lower()
    return m if m else "auto"


def apply_force_layout(strategies: List[str], mode: str) -> List[str]:
    """Override the automatic classifier with an explicit framing mode."""
    m = _normalise_layout(mode)
    if m in ("auto", ""):
        return strategies
    table = {
        "track": "TRACK",
        "general": "GENERAL",
        "blur": "GENERAL",
        "wide": "WIDE",
        "fit": "WIDE",
        "center": "CENTER",
    }
    if m in table:
        return [table[m]] * len(strategies)
    return strategies


def analyze(path: str, collect_faces: bool = True,
            force_layout: Optional[str] = None) -> MediaAnalysis:
    """Single downscaled decode pass: histograms, shots and face boxes."""
    orig_w, orig_h, fps, n_frames = probe_video(path)
    if orig_w <= 0 or orig_h <= 0:
        raise RuntimeError(f"Invalid video dimensions for {path}")

    small_w = min(ANALYSIS_MAX_WIDTH, orig_w)
    small_w -= small_w % 2
    small_h = max(2, _even(orig_h * small_w / orig_w))
    scale = orig_w / float(small_w)
    frame_bytes = small_w * small_h * 3

    proc = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path,
         "-vf", f"scale={small_w}:{small_h}",
         "-pix_fmt", "bgr24", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=frame_bytes * 4,
    )

    detector = FaceDetector() if collect_faces else None
    observations: List[FrameObservation] = []
    # A small aspect-preserving copy is enough for cheap motion/edge features.
    feat_w = 160
    feat_h = max(2, _even(small_h * feat_w / small_w))
    prev_gray: Optional[np.ndarray] = None
    canny_lo, canny_hi = 80, 160
    try:
        i = 0
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape((small_h, small_w, 3))

            # --- cheap global features (used to classify the shot) ---
            feat = cv2.resize(frame, (feat_w, feat_h), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(feat, cv2.COLOR_BGR2GRAY)
            if prev_gray is None:
                motion = 0.0
            else:
                motion = float(np.mean(cv2.absdiff(gray, prev_gray))) / 255.0
            prev_gray = gray
            edges = cv2.Canny(gray, canny_lo, canny_hi)
            edge = float(np.count_nonzero(edges)) / float(edges.size)

            obs = FrameObservation(hist=_hist_signature(frame), motion=motion, edge=edge)

            if detector is not None and i % DETECT_STRIDE == 0:
                cands = detector.detect(frame)
                obs.faces = len(cands)
                if cands:
                    bx, by, bw, bh = max(cands, key=lambda c: c["score"])["box"]
                    obs.box = (bx * scale, by * scale, bw * scale, bh * scale)
            observations.append(obs)
            i += 1
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        proc.wait()
        if detector is not None:
            detector.close()

    if not observations:
        raise RuntimeError("analysis decoded no frames")

    n_frames = len(observations)
    scenes = scenes_from_signatures([o.hist for o in observations], fps, n_frames)
    strategies = classify_scenes(observations, scenes, fps, orig_w=orig_w, orig_h=orig_h)
    strategies = apply_force_layout(strategies, force_layout or LAYOUT_MODE)
    return MediaAnalysis(fps=fps, orig_w=orig_w, orig_h=orig_h, n_frames=n_frames,
                         scenes=scenes, strategies=strategies, observations=observations)


@dataclass
class SceneFeatures:
    dur: float
    face_ratio: float
    max_faces: int
    face_area: float
    face_std: float
    face_center: float
    motion: float
    motion_rel: float
    edge: float
    edge_rel: float


def _scene_features(observations: Sequence[FrameObservation], s: int, e: int, fps: float,
                    global_motion: float, global_edge: float, orig_w: int, orig_h: int) -> SceneFeatures:
    window = [observations[i] for i in range(s, min(e, len(observations)))]
    if not window:
        return SceneFeatures(0.0, 0.0, 0, 0.0, 1.0, 0.5, 0.0, 1.0, 0.0, 1.0)

    sampled = [o for o in window if o.box is not None]
    sampled_count = max(1, sum(1 for i in range(s, min(e, len(observations))) if i % DETECT_STRIDE == 0))
    frame_area = float(max(1, orig_w * orig_h))
    centers = [(o.box[0] + o.box[2] / 2.0) / orig_w for o in sampled]
    areas = [(o.box[2] * o.box[3]) / frame_area for o in sampled]
    motion = float(np.median([o.motion for o in window]))
    edge = float(np.median([o.edge for o in window]))
    return SceneFeatures(
        dur=(e - s) / max(1.0, fps),
        face_ratio=len(sampled) / sampled_count,
        max_faces=max((o.faces for o in window), default=0),
        face_area=float(np.median(areas)) if areas else 0.0,
        face_std=float(np.std(centers)) if len(centers) > 1 else 0.0,
        face_center=float(np.mean(centers)) if centers else 0.5,
        motion=motion,
        motion_rel=motion / (global_motion + 1e-6),
        edge=edge,
        edge_rel=edge / (global_edge + 1e-6),
    )


def classify_scenes(observations: Sequence[FrameObservation],
                    scenes: Sequence[Tuple[int, int]], fps: float,
                    orig_w: int = 1920, orig_h: int = 1080) -> List[str]:
    """Decide a framing strategy per shot from local visual evidence.

    This is the fix for the "combat footage / 3D animation hijacked the crop"
    failure. The old rule was "a face was visible -> track it", which happily
    locked onto a soldier in B-roll or a presenter thumbnail in the corner of an
    explainer. The classifier here instead asks *what kind of shot is this* and
    falls back to showing the whole frame whenever it is not confident there is
    a single stable speaker:

      * TRACK   - one large, steady, near-centre face -> the only case where
                  cropping the frame is safe.
      * GENERAL - two+ steady faces (panel/interview) -> blurred bed.
      * WIDE    - anything else: graphics/animation/slides, maps, action
                  montage, many transient faces, or very short cuts -> the whole
                  frame is shown over a blurred bed so nothing is cropped away.
    """
    if not observations:
        return ["WIDE"] * len(scenes)

    glob_motion = float(np.median([o.motion for o in observations]))
    glob_edge = float(np.median([o.edge for o in observations]))

    feats = [_scene_features(observations, s, e, fps, glob_motion, glob_edge, orig_w, orig_h)
             for s, e in scenes]

    strategies: List[str] = []
    for f in feats:
        # A very short shot is a montage insert (combat cut, B-roll); never crop it.
        if f.dur < SCENE_MIN_TRACK_SECONDS:
            strategies.append("WIDE")
            continue

        # Crowds / action with 3+ faces on screen are not "a speaker"; show the
        # whole frame rather than grabbing whichever face the detector liked.
        if f.max_faces >= 3:
            strategies.append("WIDE")
            continue

        single_stable_face = (
            f.face_ratio >= FACE_RATIO_MIN
            and f.face_area >= FACE_AREA_MIN
            and f.face_std <= FACE_STD_MAX
            and f.max_faces <= 1
            and f.motion_rel <= FACE_MOTION_MAX
        )
        # A steady face parked in the corner of a graphic/explainer is not the
        # subject - the graphic is.
        corner_face = f.face_center <= 0.20 or f.face_center >= 0.80
        graphics = f.edge_rel >= EDGE_REL_GRAPHICS and f.motion_rel <= 1.2

        if single_stable_face and not (corner_face and graphics):
            strategies.append("TRACK")
        elif f.face_ratio >= 0.45 and f.max_faces >= 2 and f.face_std <= 0.30:
            strategies.append("GENERAL")
        else:
            strategies.append("WIDE")

    # Neighbour hysteresis: a lone odd shot between two agreeing neighbours
    # flips to match them, stopping the layout blinking on a busy sequence.
    max_flip = max(1, int(2.0 * fps))
    for i in range(1, len(scenes) - 1):
        if scenes[i][1] - scenes[i][0] > max_flip:
            continue
        if strategies[i - 1] == strategies[i + 1] != strategies[i]:
            strategies[i] = strategies[i - 1]
    return strategies


# --------------------------------------------------------------------------- #
# Trajectory
# --------------------------------------------------------------------------- #

def build_trajectory(analysis: MediaAnalysis, ratio: float,
                     safe_zone_ratio: Optional[float] = None) -> Tuple[List[Optional[int]], SmoothedCameraman]:
    """Per-frame crop x (None for GENERAL scenes) using the virtual camera."""
    cam = SmoothedCameraman(analysis.orig_w, analysis.orig_h, ratio, safe_zone_ratio)
    tracker = SpeakerTracker()
    xs: List[Optional[int]] = []
    scene_starts = {s for s, _ in analysis.scenes}

    scene_index = 0
    for i, obs in enumerate(analysis.observations):
        while scene_index < len(analysis.scenes) and i >= analysis.scenes[scene_index][1]:
            scene_index += 1
        strategy = analysis.strategies[scene_index] if scene_index < len(analysis.strategies) else "TRACK"

        if strategy != "TRACK":
            cam.current_cx = analysis.orig_w / 2.0
            cam.target_cx = analysis.orig_w / 2.0
            xs.append(None)
            continue

        is_scene_start = i in scene_starts
        force_snap = is_scene_start and SCENE_CUT_RESET
        if force_snap:
            tracker.reset()
            cam.begin_scene()

        if obs.box is not None and (i % DETECT_STRIDE == 0 or force_snap):
            target = tracker.get_target(
                [{"box": obs.box, "score": obs.box[2] * obs.box[3]}], i, analysis.orig_w
            )
            if target:
                cam.update_target(target[0] + target[2] / 2.0)

        cx = cam.step(force_snap=force_snap)
        half = cam.crop_w / 2.0
        x0 = int(round(max(0.0, min(analysis.orig_w - cam.crop_w, cx - half))))
        xs.append(x0)
    return xs, cam


# --------------------------------------------------------------------------- #
# Punch-ins (deliberate beat-synced push)
# --------------------------------------------------------------------------- #

def audio_envelope(path: str, window_s: float = PUNCH_WINDOW) -> List[float]:
    """Coarse RMS envelope of the clip audio (empty list when silent/unreadable)."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path,
             "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=600, check=True,
        )
    except Exception:
        return []
    data = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32)
    if data.size == 0:
        return []
    hop = max(1, int(8000 * window_s))
    n = data.size // hop
    if n <= 0:
        return []
    trimmed = data[: n * hop].reshape(n, hop)
    return np.sqrt((trimmed ** 2).mean(axis=1)).tolist()


def emphasis_times(path: str) -> List[float]:
    env = audio_envelope(path)
    if not env:
        return []
    vals = np.asarray(env, dtype=float)
    baseline = float(np.median(vals))
    peak = float(vals.max())
    if peak - baseline <= 1e-6:
        return []
    threshold = baseline + (peak - baseline) * PUNCH_PROMINENCE
    times: List[float] = []
    last = -1e9
    for i, v in enumerate(vals):
        t = i * PUNCH_WINDOW
        if v >= threshold and t - last >= PUNCH_MIN_GAP:
            times.append(round(t, 3))
            last = t
    return times


def _ease(t: float) -> float:
    t = min(max(t, 0.0), 1.0)
    return t * t * (3.0 - 2.0 * t)


def zoom_curve(n_frames: int, fps: float, beats: Sequence[float], start_offset: float = 0.0,
               max_zoom: float = PUNCH_MAX_ZOOM) -> List[float]:
    zooms = [1.0] * max(0, n_frames)
    if not zooms or max_zoom <= 1.0:
        return zooms
    span = PUNCH_RISE + PUNCH_HOLD + PUNCH_FALL
    for t in beats:
        local = t - start_offset
        if local <= -span or local >= n_frames / fps:
            continue
        for f in range(max(0, int(local * fps)), min(n_frames, int((local + span) * fps) + 1)):
            dt = f / fps - local
            if dt < 0:
                continue
            if dt < PUNCH_RISE:
                amount = _ease(dt / PUNCH_RISE)
            elif dt < PUNCH_RISE + PUNCH_HOLD:
                amount = 1.0
            elif dt < span:
                amount = 1.0 - _ease((dt - PUNCH_RISE - PUNCH_HOLD) / PUNCH_FALL)
            else:
                continue
            zooms[f] = max(zooms[f], 1.0 + (max_zoom - 1.0) * amount)
    return zooms


def crop_boxes(xs: Sequence[int], zooms: Sequence[float], crop_w: float, crop_h: float,
               orig_w: int, orig_h: int) -> List[Tuple[int, int, int, int]]:
    """Per-frame (w, h, x, y); zooming about the tracked crop centre."""
    boxes: List[Tuple[int, int, int, int]] = []
    for i, x in enumerate(xs):
        z = zooms[i] if i < len(zooms) else 1.0
        w = _even(crop_w / z)
        h = _even(crop_h / z)
        w = max(2, min(w, orig_w))
        h = max(2, min(h, orig_h))
        cx = x + crop_w / 2.0
        cy = crop_h / 2.0 if crop_h >= orig_h else orig_h / 2.0
        nx = int(round(cx - w / 2.0))
        ny = int(round(cy - h / 2.0))
        nx = max(0, min(nx, orig_w - w))
        ny = max(0, min(ny, orig_h - h))
        # Keep even AND in range after the even-rounding.
        nx = max(0, min(_even(nx), orig_w - w))
        ny = max(0, min(_even(ny), orig_h - h))
        boxes.append((nx, ny, w, h))
    return boxes


def _sendcmd_lines(boxes: Sequence[Tuple[int, int, int, int]], fps: float,
                   target: str = "crop@c") -> List[str]:
    lines: List[str] = []
    prev: Optional[Tuple[int, int, int, int]] = None
    for i, (x, y, w, h) in enumerate(boxes):
        if (x, y, w, h) == prev:
            continue
        t = i / fps
        px, py, pw, ph = prev if prev is not None else (None, None, None, None)
        if x != px:
            lines.append(f"{t:.4f} {target} x {x};")
        if y != py:
            lines.append(f"{t:.4f} {target} y {y};")
        if w != pw:
            lines.append(f"{t:.4f} {target} w {w};")
        if h != ph:
            lines.append(f"{t:.4f} {target} h {h};")
        prev = (x, y, w, h)
    return lines


# --------------------------------------------------------------------------- #
# Render (ffmpeg-native)
# --------------------------------------------------------------------------- #

def _general_graph(out_w: int, out_h: int, orig_w: int, orig_h: int,
                   content_h: Optional[int] = None) -> str:
    """Blurred-background layout: the foreground sits over a blurred copy.

    ``content_h=None`` (GENERAL) scales the foreground to ~42% of the output
    height, cropping the sides for presence on group shots. Passing the
    full-width height (WIDE) keeps the **entire** frame — the safe choice for
    graphics, animations, slides and action montage where cropping side content
    is exactly the bug we are avoiding.
    """
    full_width_h = _even(out_w * orig_h / float(orig_w))
    if content_h is None:
        fg_h = max(_even(out_h * GENERAL_CONTENT_HEIGHT_RATIO), full_width_h, 2)
    else:
        fg_h = max(_even(content_h), 2)
    fg_h += fg_h % 2
    return (
        f"[0:v]split=2[bga][fga];"
        f"[bga]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h},gblur=sigma={BLUR_SIGMA}[bg];"
        f"[fga]scale=-2:{fg_h},crop=w=min(iw\\,{out_w}):h=ih[fg];"
        f"[bg][fg]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1[v]"
    )


def _full_width_height(out_w: int, orig_w: int, orig_h: int) -> int:
    return _even(out_w * orig_h / float(orig_w))


def render_reframe(in_path: str, out_path: str, analysis: MediaAnalysis,
                   xs: Sequence[Optional[int]], cam: SmoothedCameraman,
                   ratio: float, punch_beats: Sequence[float] = ()) -> str:
    """Render the reframe from the computed camera path, then mux source audio."""
    out_w, out_h = delivery_size(analysis.orig_w, analysis.orig_h, ratio)
    fps = analysis.fps
    crop_w, crop_h = cam.crop_w, cam.crop_h
    crop_y = int(max(0, (analysis.orig_h - crop_h)) // 2)

    workdir = tempfile.mkdtemp(prefix="reframe_")
    segments: List[str] = []
    try:
        for idx, (start_f, end_f) in enumerate(analysis.scenes):
            end_f = min(end_f, len(xs))
            if end_f <= start_f:
                continue
            strategy = analysis.strategies[idx]
            seg_name = f"seg_{idx:03d}.mp4"
            ss = start_f / fps
            dur = (end_f - start_f) / fps

            if strategy == "WIDE":
                graph = _general_graph(out_w, out_h, analysis.orig_w, analysis.orig_h,
                                       content_h=_full_width_height(out_w, analysis.orig_w, analysis.orig_h))
            elif strategy == "GENERAL":
                graph = _general_graph(out_w, out_h, analysis.orig_w, analysis.orig_h)
            elif strategy == "CENTER":
                cw = int(crop_w)
                ch = int(crop_h)
                graph = (
                    f"[0:v]crop={cw}:{ch}:(iw-{cw})/2:(ih-{ch})/2,"
                    f"scale={out_w}:{out_h}:flags=lanczos,setsar=1[v]"
                )
            else:
                seg_xs = [int(x or 0) for x in xs[start_f:end_f]]
                if punch_beats:
                    zooms = zoom_curve(len(seg_xs), fps, punch_beats, start_offset=ss)
                    boxes = crop_boxes(seg_xs, zooms, crop_w, crop_h,
                                       analysis.orig_w, analysis.orig_h)
                else:
                    boxes = [(x, crop_y, int(crop_w), int(crop_h)) for x in seg_xs]
                if not boxes:
                    continue
                cmd_name = f"cmd_{idx:03d}.txt"
                with open(os.path.join(workdir, cmd_name), "w", encoding="ascii") as f:
                    f.write("\n".join(_sendcmd_lines(boxes, fps)) + "\n")
                bx, by, bw, bh = boxes[0]
                graph = (
                    f"[0:v]sendcmd=f={cmd_name},"
                    f"crop@c=w={bw}:h={bh}:x={bx}:y={by},"
                    f"scale={out_w}:{out_h}:flags=lanczos,setsar=1[v]"
                )

            _run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-ss", f"{ss:.4f}", "-t", f"{dur:.4f}", "-i", in_path,
                "-filter_complex", graph, "-map", "[v]",
                "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
                "-pix_fmt", "yuv420p", "-an", seg_name,
            ], cwd=workdir)
            segments.append(seg_name)

        if not segments:
            raise RuntimeError("reframe produced no segments")

        with open(os.path.join(workdir, "concat.txt"), "w", encoding="utf-8") as f:
            for s in segments:
                f.write(f"file '{s}'\n")

        _run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", "concat.txt",
            "-i", in_path,
            "-map", "0:v:0", "-map", "1:a:0?",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            out_path,
        ], cwd=workdir)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return out_path


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #

def reframe_vertical(in_path: str, out_path: str, aspect_ratio: str = "9:16",
                     verbose: bool = True,
                     safe_zone_ratio: Optional[float] = None,
                     force_layout: Optional[str] = None,
                     punch_in: Optional[bool] = None) -> str:
    """Reframe a landscape clip into a vertical clip with a scene-aware camera.

    ``force_layout``: 'auto' (classifier), 'track', 'general'/'blur',
    'wide'/'fit', or 'center'. Always writes a playable `out_path`; on any
    analysis/render failure it falls back to a stable centred crop.
    """
    ratio = parse_ratio(aspect_ratio)
    layout = force_layout or LAYOUT_MODE

    try:
        analysis = analyze(in_path, force_layout=layout)
    except Exception as e:  # noqa: BLE001
        print(f"[reframe] analysis failed ({e}) — centre-crop fallback", flush=True)
        return _fallback_center_crop(in_path, out_path, ratio)

    # Vertical source: nothing to reframe, just normalise the size.
    if source_already_fits(analysis.orig_w, analysis.orig_h, ratio):
        if verbose:
            print("[reframe] source already vertical — normalising size only", flush=True)
        return _fallback_center_crop(in_path, out_path, ratio, scale_only=True)

    try:
        xs, cam = build_trajectory(analysis, ratio, safe_zone_ratio=safe_zone_ratio)
        beats = emphasis_times(in_path) if (PUNCH_IN if punch_in is None else punch_in) else []
        if verbose:
            from collections import Counter
            counts = Counter(analysis.strategies)
            pans = sum(1 for x in xs if x is not None)
            print(
                f"[reframe] {len(analysis.scenes)} scene(s) {dict(counts)} | layout={layout} | "
                f"crop {int(cam.crop_w)}x{int(cam.crop_h)} @ {analysis.fps:.0f}fps | "
                f"{pans} tracked frames | {len(beats)} punch-in beat(s)",
                flush=True,
            )
        return render_reframe(in_path, out_path, analysis, xs, cam, ratio, punch_beats=beats)
    except Exception as e:  # noqa: BLE001
        print(f"[reframe] render failed ({e}) — centre-crop fallback", flush=True)
        return _fallback_center_crop(in_path, out_path, ratio)


def fit_vertical(in_path: str, out_path: str, aspect_ratio: str = "9:16",
                 verbose: bool = True) -> str:
    """No-crop fit for clips that are already framed and cut ("direct clip" mode).

    The whole source frame is scaled to the delivery canvas over a blurred bed —
    the same treatment as the WIDE layout, but with **no analysis pass, no
    MediaPipe, no shot detection and no camera**. An already-vertical source
    therefore fills the frame exactly; a landscape source keeps every pixel.
    """
    ratio = parse_ratio(aspect_ratio)
    try:
        orig_w, orig_h, _, _ = probe_video(in_path)
        if orig_w <= 0 or orig_h <= 0:
            raise RuntimeError("invalid video dimensions")
        out_w, out_h = delivery_size(orig_w, orig_h, ratio)
        if verbose:
            print(f"[direct] fitting whole frame {orig_w}x{orig_h} -> {out_w}x{out_h} (no crop)", flush=True)
        graph = _general_graph(out_w, out_h, orig_w, orig_h,
                               content_h=_full_width_height(out_w, orig_w, orig_h))
        _run([
            "ffmpeg", "-y", "-loglevel", "error", "-i", in_path,
            "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?",
            "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
            "-movflags", "+faststart", out_path,
        ])
    except Exception as e:  # noqa: BLE001
        print(f"[direct] fit failed ({e}) - scale/pad fallback", flush=True)
        return _fallback_center_crop(in_path, out_path, ratio, scale_only=True)
    return out_path


def _fallback_center_crop(in_path: str, out_path: str, ratio: float, scale_only: bool = False) -> str:
    orig_w, orig_h, _, _ = probe_video(in_path)
    out_w, out_h = delivery_size(orig_w, orig_h, ratio)
    if scale_only:
        vf = f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    else:
        crop_w = _even(min(orig_w, orig_h * ratio))
        crop_h = _even(min(orig_h, crop_w / ratio))
        vf = (f"crop={crop_w}:{crop_h}:(iw-{crop_w})/2:0,"
              f"scale={out_w}:{out_h}:flags=lanczos,setsar=1")
    _run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", in_path,
        "-vf", vf, "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", out_path,
    ])
    return out_path


__all__ = [
    "reframe_vertical", "fit_vertical", "analyze", "build_trajectory", "delivery_size",
    "parse_ratio", "SmoothedCameraman", "SpeakerTracker", "scenes_from_signatures",
    "classify_scenes", "apply_force_layout", "emphasis_times", "zoom_curve",
    "crop_boxes", "audio_envelope", "LAYOUT_MODE", "SCENE_STRATEGIES",
]
