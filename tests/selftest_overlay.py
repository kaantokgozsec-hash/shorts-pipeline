import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from PIL import Image
from shorts_generator import overlay

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "overlay_selftest")
os.makedirs(TMP, exist_ok=True)


def find_overlay():
    ovs = overlay.list_overlays()
    assert ovs, "no overlay images found (expected JUPITER_MATERIALS\\PNG\\bug.png)"
    return ovs[0]["name"]


def test_geometry_normalized():
    name = find_overlay()
    spec = {"image": name, "cx": 0.5, "cy": 0.5, "width": 0.5, "rotation": 0}
    g = overlay.overlay_geometry(spec, 1080, 1920)
    assert g is not None
    # 50% width -> 540 px; centred -> x = (1080-540)/2
    assert abs(g["width"] - 540) <= 2, g["width"]
    assert abs(g["x"] - 270) <= 2, g["x"]
    # Same normalized spec on a 1:1 frame scales proportionally
    g2 = overlay.overlay_geometry(spec, 1080, 1080)
    assert abs(g2["width"] - 540) <= 2 and abs(g2["x"] - 270) <= 2, g2
    assert abs(g2["y"] - (1080 - g2["height"]) / 2) <= 2, g2
    print("  geometry OK (normalized, resolution-proof)")


def test_apply():
    name = find_overlay()
    src = os.path.join(TMP, "black.mp4")
    subprocess.run([FF, "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:size=1080x1920:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                   check=True)

    out = os.path.join(TMP, "overlaid.mp4")
    overlay.apply_overlay(src, out, {"image": name, "cx": 0.5, "cy": 0.5,
                                     "width": 0.5, "rotation": 0, "opacity": 1.0},
                          verbose=False)

    # duration preserved
    pr = overlay.probe_video_size(out)
    assert pr == (1080, 1920), pr

    frame = os.path.join(TMP, "f.png")
    subprocess.run([FF, "-y", "-loglevel", "error", "-ss", "1", "-i", out,
                    "-frames:v", "1", frame], check=True)
    im = Image.open(frame).convert("RGB")

    # Count non-black pixels inside the overlay's bounding box; the PNG has
    # transparent gaps, so a single centre sample is unreliable.
    spec = {"image": name, "cx": 0.5, "cy": 0.5, "width": 0.5, "rotation": 0, "opacity": 1.0}
    g = overlay.overlay_geometry(spec, 1080, 1920)
    x0 = max(0, g["x"]); y0 = max(0, g["y"])
    x1 = min(im.width, g["x"] + g["rotated_w"]); y1 = min(im.height, g["y"] + g["rotated_h"])
    box = im.crop((x0, y0, x1, y1))
    bright = sum(1 for p in box.getdata() if (p[0] + p[1] + p[2]) > 60)
    assert bright > 300, f"overlay barely visible in box ({bright} bright px)"
    print(f"  apply OK ({bright} overlay pixels in the composited box)")


if __name__ == "__main__":
    print("overlay self-test")
    test_geometry_normalized()
    test_apply()
    print("ALL PASS")
