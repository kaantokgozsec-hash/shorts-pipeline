"""Mirror AGENT_HANDOFF.md to the Desktop as a standalone, findable copy.

The repo copy is canonical. This writes a copy next to the project folder (on the
Desktop by default) so the handoff is findable without opening the repository.

Run manually:      python tools/sync_handoff.py
Automatic:         run_dashboard.py calls this on every launch.

Env:
    HANDOFF_MIRROR   full path to write (default: <Desktop>/shorts_pipeline_HANDOFF.md)
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT_ROOT / "AGENT_HANDOFF.md"


def _desktop() -> Path:
    for candidate in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if candidate.is_dir():
            return candidate
    return Path.home()


def mirror_path() -> Path:
    override = os.getenv("HANDOFF_MIRROR", "").strip()
    if override:
        return Path(override).expanduser()
    return _desktop() / "shorts_pipeline_HANDOFF.md"


def sync(verbose: bool = True) -> Path:
    """Write the desktop copy. Returns the destination path."""
    dest = mirror_path()
    if not SOURCE.is_file():
        raise FileNotFoundError(f"missing {SOURCE}")

    body = SOURCE.read_text(encoding="utf-8")
    header = (
        f"<!-- AUTO-COPIED from {SOURCE} on {time.strftime('%Y-%m-%d %H:%M')}. "
        f"The repository copy is canonical; this file is refreshed every time the "
        f"dashboard starts. -->\n\n"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)

    # Write to a temp file then replace, so a reader never sees a half-written
    # copy. newline="\n" keeps the mirror byte-identical to the repo copy.
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(header + body)
    os.replace(tmp, dest)

    if verbose:
        print(f"[handoff] mirrored to {dest}")
    return dest


def main() -> int:
    sys.path.insert(0, str(PROJECT_ROOT))
    try:
        sync()
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[handoff] mirror failed: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
