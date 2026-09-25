"""Dashboard Runner.

Starts FastAPI Uvicorn server on port 8555 and automatically launches the browser.
"""

import os
import sys
import threading
import time
import webbrowser
import uvicorn

# Ensure UTF-8 on Windows cp1254 consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PORT = 8555
HOST = "127.0.0.1"


def _open_browser():
    time.sleep(1.2)
    url = f"http://{HOST}:{PORT}"
    print(f"\n[Autonomous Shorts Studio] Opening web dashboard at {url}...")
    webbrowser.open(url)


def main():
    print("=" * 70)
    print("  AUTONOMOUS SHORTS STUDIO (MediaPipe + Captacity + DeepSeek 4.1)")
    print(f"  Starting local dashboard server at http://{HOST}:{PORT}")
    print("=" * 70)

    threading.Thread(target=_open_browser, daemon=True).start()

    uvicorn.run(
        "server:app",
        host=HOST,
        port=PORT,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
