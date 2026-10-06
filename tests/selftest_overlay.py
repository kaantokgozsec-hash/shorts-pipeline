import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from PIL import Image
from shorts_generator import overlay

FF = os.environ.get("FFMPEG_BIN", "ffmpeg")
TMP = os.path.join(os.environ.get("TEMP", "."), "overlay_selftest")
os.makedirs(TMP, exist_ok=True)


def bright_png(path, w=200, h=100):
    """A deterministic, fully-opaque bright image (independent of user files)."""
    im = Image.new("RGBA", (w, h), (255, 0, 0, 255))
    im.save(path)
    return path


def test_library():
    ovs = overlay.list_overlays()
    assert ovs, "no overlay images found (expected JUPITER_MATERIALS\\PNG or assets/overlays)"
    names = [o["name"] for o in ovs]
    assert all(o["width"] > 0 and o["height"] > 0 for o in ovs), ovs
    print(f"  library OK ({len(ovs)} images: {', '.join(names[:4])})")


def test_geometry_normalized():
    img = bright_png(os.path.join(TMP, "red.png"))
    g = overlay.overlay_geometry({"image": img, "cx": 0.5, "cy": 0.5, "width": 0.5, "rotation": 0}, 1080, 1920)
    assert abs(g["width"] - 540) <= 2, g["width"]
    assert abs(g["x"] - 270) <= 2, g["x"]
    g2 = overlay.overlay_geometry({"image": img, "cx": 0.5, "cy": 0.5, "width": 0.5, "rotation": 0}, 1080, 1080)
    assert abs(g2["width"] - 540) <= 2 and abs(g2["y"] - (1080 - g2["height"]) / 2) <= 2, g2
    print("  geometry OK (normalized, resolution-proof)")


def test_rotation_geometry():
    img = bright_png(os.path.join(TMP, "red.png"))
    g = overlay.overlay_geometry({"image": img, "cx": 0.5, "cy": 0.5, "width": 0.38, "rotation": 1}, 1080, 1920)
    # 1 degree must only slightly grow the box. The old `rotw(iw)` bug produced a
    # garbage canvas (240x430 instead of 414x238) and cropped the image.
    assert g["rotated_w"] >= g["width"] and g["rotated_h"] >= g["height"], g
    assert g["rotated_w"] < g["width"] * 1.10, g
    assert g["rotated_h"] < g["height"] * 1.30, g

    g90 = overlay.overlay_geometry({"image": img, "cx": 0.5, "cy": 0.5, "width": 0.5, "rotation": 90}, 1080, 1920)
    assert abs(g90["rotated_w"] - g90["height"]) <= 3, g90
    assert abs(g90["rotated_h"] - g90["width"]) <= 3, g90
    print("  rotation geometry OK (1deg + 90deg swap)")


def test_apply_multi():
    img = bright_png(os.path.join(TMP, "red.png"))
    src = os.path.join(TMP, "black.mp4")
    subprocess.run([FF, "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=black:size=1080x1920:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                   check=True)

    specs = [
        {"image": img, "cx": 0.5, "cy": 0.25, "width": 0.45, "rotation": 0, "opacity": 1.0},
        {"image": img, "cx": 0.5, "cy": 0.75, "width": 0.45, "rotation": 0, "opacity": 1.0},
    ]
    out = os.path.join(TMP, "overlaid.mp4")
    overlay.apply_overlay(src, out, specs, verbose=False)

    frame = os.path.join(TMP, "f.png")
    subprocess.run([FF, "-y", "-loglevel", "error", "-ss", "1", "-i", out,
                    "-frames:v", "1", frame], check=True)
    im = Image.open(frame).convert("RGB")
    assert im.size == (1080, 1920), im.size

    def red_count(cy_n):
        cy = int(cy_n * im.height)
        box = im.crop((300, max(0, cy - 120), 780, min(im.height, cy + 120)))
        return sum(1 for p in box.getdata() if p[0] > 120 and p[1] < 90 and p[2] < 90)

    top = red_count(0.25)
    bottom = red_count(0.75)
    assert top > 500, f"top overlay missing ({top})"
    assert bottom > 500, f"bottom overlay missing ({bottom})"
    print(f"  multi-overlay OK (top {top} px, bottom {bottom} px)")


def test_disabled_is_skipped():
    img = bright_png(os.path.join(TMP, "red.png"))
    src = os.path.join(TMP, "black.mp4")
    out = os.path.join(TMP, "skip.mp4")
    try:
        overlay.apply_overlay(src, out, [{"image": img, "enabled": False}], verbose=False)
        raise AssertionError("expected RuntimeError when every overlay is disabled")
    except RuntimeError:
        print("  disabled overlay OK (skipped, no-op guarded)")


def test_deleted_overlays_stay_deleted():
    # An empty list must stay empty: the legacy single slot must never
    # resurrect an overlay the operator already deleted.
    assert overlay.specs_from_settings({"overlays": [], "overlay": {"image": "old.png", "enabled": True}}) == []
    assert overlay.specs_from_settings({"overlay": {"image": "old.png"}}) == [{"image": "old.png"}]
    assert overlay.specs_from_settings({"overlays": [{"image": "new.png"}]}) == [{"image": "new.png"}]
    assert overlay.specs_from_settings({}) == []
    print("  deleted overlays stay deleted OK (no legacy resurrection)")


if __name__ == "__main__":
    print("overlay self-test")
    test_library()
    test_geometry_normalized()
    test_rotation_geometry()
    test_apply_multi()
    test_disabled_is_skipped()
    test_deleted_overlays_stay_deleted()
    print("ALL PASS")
