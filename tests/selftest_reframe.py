import os
import sys
import subprocess

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
from shorts_generator.local import reframe as rf

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "reframe_selftest")
os.makedirs(TMP, exist_ok=True)


def _run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def make_video(path, seconds=4, size="640x360", pattern="testsrc"):
    _run([FF, "-y", "-loglevel", "error", "-f", "lavfi",
          "-i", f"{pattern}=size={size}:rate=30:duration={seconds}",
          "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path])


def test_camera():
    cam = rf.SmoothedCameraman(1280, 720, 9 / 16)
    assert abs(cam.crop_w - 405) < 3, cam.crop_w
    xs = []
    # subject jumps right at frame 10: camera should not snap instantly...
    cam.begin_scene()
    cam.update_target(640)
    xs.append(cam.step())
    for _ in range(20):
        xs.append(cam.step())
    before = cam.current_cx
    # A jump must be confirmed by repeated detections before the cam commits.
    cam.update_target(1100)
    xs.append(cam.step())
    assert abs(cam.current_cx - before) < 1e-6, "camera moved before jump confirmed"
    for _ in range(rf.JUMP_CONFIRM_FRAMES):
        cam.update_target(1100)
    for _ in range(40):
        xs.append(cam.step())
    assert cam.current_cx > before + 50, "camera never panned toward new target"
    # no overshoot past target
    assert cam.current_cx <= cam.target_cx + 1e-6
    print("  camera OK  (xs range", min(xs), max(xs), ")")


def test_tracker():
    tr = rf.SpeakerTracker()
    a = [{"box": [100, 100, 80, 80], "score": 80 * 80}]
    b = [{"box": [1000, 100, 90, 90], "score": 90 * 90}]
    for i in range(20):
        tr.get_target(a if i % 4 else a, i, 1280)
    box = tr.get_target(a, 20, 1280)
    assert box is not None
    # a slightly bigger competing face must NOT steal focus during cooldown
    stolen = tr.get_target(b, 25, 1280)
    assert abs(stolen[0] - 100) < 2, f"speaker switched too early: {stolen}"
    print("  tracker OK (sticky)")


def test_scenes():
    sigs = [np.ones((32, 32), dtype=np.float32) * 0.5 for _ in range(60)]
    for i in range(30, 60):
        s = np.zeros((32, 32), dtype=np.float32)
        s[5:10, 5:10] = 1.0
        sigs[i] = s
    scenes = rf.scenes_from_signatures(sigs, fps=30.0, n_frames=60, min_seconds=0.3)
    assert len(scenes) >= 2, scenes
    assert scenes[0][0] == 0
    assert scenes[-1][1] == 60
    print("  scenes OK", scenes)


def test_zoom_boxes():
    z = rf.zoom_curve(90, 30.0, [1.0], max_zoom=1.10)
    assert max(z) > 1.0 and z[0] == 1.0
    boxes = rf.crop_boxes([100] * len(z), z, 405, 720, 1280, 720)
    ws = [b[2] for b in boxes]
    assert max(ws) < 405 and min(ws) >= 360, (min(ws), max(ws))
    for x, y, w, h in boxes:
        assert 0 <= x and x + w <= 1280 and 0 <= y and y + h <= 720
    print("  zoom/boxes OK (w", min(ws), "->", max(ws), ")")


def test_render_track():
    """Fake the detector to return a moving box -> exercise TRACK render path."""
    src = os.path.join(TMP, "in.mp4")
    make_video(src, seconds=4)

    class FakeDet:
        def __init__(self, *a, **k):
            self.n = 0

        def detect(self, frame):
            self.n += 1
            cx = 120 + (self.n * 6) % 400
            return [{"box": [cx, 120, 90, 90], "score": 8100}]

        def close(self):
            pass

    rf.FaceDetector = FakeDet
    out = os.path.join(TMP, "out_track.mp4")
    rf.reframe_vertical(src, out, "9:16")
    w, h, fps, n = rf.probe_video(out)
    assert (w, h) == (1080, 1920), (w, h)
    assert n > 0
    print(f"  TRACK render OK ({w}x{h}, {n} frames)")


def test_render_general():
    src = os.path.join(TMP, "in2.mp4")
    make_video(src, seconds=4)

    class NoFace:
        def __init__(self, *a, **k):
            pass

        def detect(self, frame):
            return []

        def close(self):
            pass

    rf.FaceDetector = NoFace
    out = os.path.join(TMP, "out_general.mp4")
    rf.reframe_vertical(src, out, "9:16")
    w, h, fps, n = rf.probe_video(out)
    assert (w, h) == (1080, 1920), (w, h)
    assert n > 0
    print(f"  GENERAL render OK ({w}x{h}, {n} frames)")


if __name__ == "__main__":
    print("reframe self-test")
    test_camera()
    test_tracker()
    test_scenes()
    test_zoom_boxes()
    test_render_general()
    test_render_track()
    print("ALL PASS")
