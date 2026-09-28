import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
from shorts_generator.local import reframe as rf

# Make every frame "sampled" so the synthetic observations behave like a real
# DETECT_STRIDE=1 run.
rf.DETECT_STRIDE = 1

OW, OH = 1920, 1080


def frame(box=None, faces=1, motion=0.02, edge=0.04):
    return rf.FrameObservation(hist=np.ones((8, 8), dtype=np.float32), box=box,
                               faces=faces, motion=motion, edge=edge)


def run_case(scene_specs):
    obs = []
    scenes = []
    idx = 0
    for spec in scene_specs:
        n = spec["n"]
        for _ in range(n):
            obs.append(frame(box=spec.get("box"), faces=spec.get("faces", 1),
                             motion=spec.get("motion", 0.02), edge=spec.get("edge", 0.04)))
        scenes.append((idx, idx + n))
        idx += n
    return rf.classify_scenes(obs, scenes, fps=30.0, orig_w=OW, orig_h=OH)


def big_face(cx_frac, size=380):
    cx = cx_frac * OW
    return [cx - size / 2, 200, size, size]


def test_talking_head():
    strat = run_case([{"n": 120, "box": big_face(0.5), "faces": 1,
                       "motion": 0.02, "edge": 0.04}])
    assert strat == ["TRACK"], strat
    print("  talking head -> TRACK")


def test_full_mix():
    # 0 talking head, 1 3D animation/graphics (no face), 2 combat montage,
    # 3 corner presenter over a graphic, 4 two-speaker panel.
    specs = [
        {"n": 120, "box": big_face(0.50, 420), "faces": 1, "motion": 0.02, "edge": 0.040},
        {"n": 120, "box": None, "faces": 0, "motion": 0.02, "edge": 0.140},
        {"n": 120, "box": big_face(0.40, 150), "faces": 3, "motion": 0.11, "edge": 0.060},
        {"n": 120, "box": big_face(0.92, 300), "faces": 1, "motion": 0.02, "edge": 0.150},
        {"n": 120, "box": big_face(0.35, 400), "faces": 2, "motion": 0.03, "edge": 0.050},
    ]
    strat = run_case(specs)
    assert strat[0] == "TRACK", strat
    assert strat[1] == "WIDE", strat        # animation / graphics
    assert strat[2] == "WIDE", strat        # combat montage (3+ faces)
    assert strat[3] == "WIDE", strat        # corner face over a graphic
    assert strat[4] == "GENERAL", strat     # two-speaker panel
    print("  full mix ->", strat)


def test_short_cut_is_wide():
    strat = run_case([
        {"n": 120, "box": big_face(0.5), "faces": 1, "motion": 0.02, "edge": 0.04},
        {"n": 20, "box": big_face(0.5), "faces": 1, "motion": 0.02, "edge": 0.04},  # 0.66s
    ])
    assert strat[1] == "WIDE", strat
    print("  short insert -> WIDE")


def test_force_layout():
    base = ["TRACK", "GENERAL", "WIDE"]
    assert rf.apply_force_layout(base, "auto") == base
    assert rf.apply_force_layout(base, "wide") == ["WIDE"] * 3
    assert rf.apply_force_layout(base, "fit") == ["WIDE"] * 3
    assert rf.apply_force_layout(base, "center") == ["CENTER"] * 3
    assert rf.apply_force_layout(base, "track") == ["TRACK"] * 3
    print("  force layout OK")


if __name__ == "__main__":
    print("content classifier self-test")
    test_talking_head()
    test_full_mix()
    test_short_cut_is_wide()
    test_force_layout()
    print("ALL PASS")
