"""Dashboard Runner.

Starts FastAPI Uvicorn server on port 8555 and automatically launches the browser.

An existing Studio instance is reused so double-clicking the launcher never
interrupts renders. Use --restart to replace an idle instance after code changes;
active jobs and unrelated port owners are protected. PID lookup is independent
of the Windows display language.
"""

import os
import faulthandler
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import argparse
import json
from urllib.request import urlopen
from urllib.error import HTTPError

import uvicorn

# Ensure UTF-8 on Windows cp1254 consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PORT = 8555
HOST = "127.0.0.1"


class _Tee:
    """Mirror stdout/stderr into a log file so a crash is still on disk."""

    def __init__(self, stream, handle):
        self._stream = stream
        self._handle = handle

    def write(self, data):
        try:
            self._stream.write(data)
        except Exception:
            pass
        try:
            self._handle.write(data)
            self._handle.flush()
        except Exception:
            pass
        return len(data)

    def flush(self):
        for s in (self._stream, self._handle):
            try:
                s.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _quiet_asyncio() -> None:
    """Stop the harmless 'connection reset' tracebacks from flooding the log.

    Every HTML5 video seek aborts the previous response; on the Windows Proactor
    loop that logs a full ConnectionResetError traceback each time. It is benign
    (documented in the handout) and was drowning out the useful lines.
    """
    import asyncio

    def handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        loop.default_exception_handler(context)

    try:
        base = type(asyncio.get_event_loop_policy())

        class _QuietPolicy(base):  # type: ignore[misc, valid-type]
            def new_event_loop(self):
                loop = super().new_event_loop()
                loop.set_exception_handler(handler)
                return loop

        asyncio.set_event_loop_policy(_QuietPolicy())
    except Exception:
        pass

    # Belt and braces: asyncio logs those callbacks through the 'asyncio'
    # logger, so filter them there too (this works regardless of how the
    # event loop was created).
    import logging

    class _DropReset(logging.Filter):
        def filter(self, record):
            try:
                msg = record.getMessage()
            except Exception:
                return True
            if "ConnectionResetError" in msg or "_call_connection_lost" in msg:
                return False
            return True

    logging.getLogger("asyncio").addFilter(_DropReset())


def _sync_handoff() -> None:
    """Refresh the Desktop copy of AGENT_HANDOFF.md (best-effort, never fatal)."""
    try:
        import importlib.util

        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "sync_handoff.py")
        spec = importlib.util.spec_from_file_location("sync_handoff", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        mod.sync(verbose=False)
    except Exception:
        pass


def _setup_logging() -> None:
    """Capture crashes and unhandled exceptions to data/*.log.

    Native crashes (e.g. 0xc0000409 from MediaPipe/OpenCV/TFLite) kill the
    process with no Python traceback. faulthandler dumps the stacks of every
    thread at that moment, and the tee keeps the console output on disk.
    """
    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(data_dir, exist_ok=True)
    try:
        crash_fh = open(os.path.join(data_dir, "crash.log"), "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=crash_fh, all_threads=True)
    except Exception:
        pass
    try:
        log_fh = open(os.path.join(data_dir, "server.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = _Tee(sys.stdout, log_fh)
        sys.stderr = _Tee(sys.stderr, log_fh)
    except Exception:
        pass

    def _hook(exc_type, exc, tb):
        import traceback
        try:
            sys.__stderr__.write("".join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:
            pass

    sys.excepthook = _hook
    try:
        threading.excepthook = lambda args: _hook(args.exc_type, args.exc_value, args.exc_traceback)
    except Exception:
        pass


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, port)) == 0


def _listening_pids(port: int):
    """PIDs listening on a local port, without relying on the netstat state word."""
    pids = set()

    # Preferred: PowerShell cmdlet — exact, locale-independent.
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-NetTCPConnection -LocalPort {port} -State Listen "
             f"-ErrorAction SilentlyContinue).OwningProcess"],
            capture_output=True, text=True, timeout=20,
            encoding="utf-8", errors="replace",
        )
        for tok in (out.stdout or "").split():
            if tok.isdigit():
                pids.add(int(tok))
    except Exception:
        pass
    if pids:
        return pids

    # Fallback: parse netstat but match the LOCAL address + wildcard remote
    # (0.0.0.0:0). This avoids the localised state word entirely.
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=20,
                             encoding="utf-8", errors="replace")
        local_v4 = f"{HOST}:{port}"
        local_v6 = f"[::1]:{port}"
        for line in (out.stdout or "").splitlines():
            parts = line.split()
            if (len(parts) >= 5 and parts[0].upper() in ("TCP", "TCPV6")
                    and parts[1] in (local_v4, local_v6)
                    and parts[2].startswith("0.0.0.0:0")
                    and parts[-1].isdigit()):
                pids.add(int(parts[-1]))
    except Exception:
        pass
    return pids


def free_port(port: int) -> None:
    """Stop any previous Studio instance still holding the port."""
    if not _port_in_use(port):
        return

    my_pid = os.getpid()
    for _ in range(3):
        pids = {p for p in _listening_pids(port) if p != my_pid}
        if not pids:
            break
        for pid in sorted(pids):
            print(f"[port] Stopping previous instance on {port} (PID {pid})...")
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=20)
            except Exception as e:  # noqa: BLE001
                print(f"[port] Could not stop PID {pid}: {e}")
        for _ in range(20):  # wait up to ~5s for the socket to release
            if not _port_in_use(port):
                print(f"[port] Port {port} is now free.")
                return
            time.sleep(0.25)

    if _port_in_use(port):
        print(f"[port] Warning: port {port} is still in use. "
              f"Close other Studio windows and try again.")


def _open_browser():
    time.sleep(1.2)
    url = f"http://{HOST}:{PORT}"
    print(f"\n[Autonomous Shorts Studio] Opening web dashboard at {url}...")
    webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description="Launch Shorts Studio without interrupting running jobs.")
    parser.add_argument("--restart", action="store_true", help="Restart an idle Studio instance to load code changes")
    args = parser.parse_args()
    _setup_logging()
    _quiet_asyncio()
    _sync_handoff()
    print("=" * 70)
    print("  AUTONOMOUS SHORTS STUDIO")
    print(f"  Starting local dashboard server at http://{HOST}:{PORT}")
    print("=" * 70)

    if _port_in_use(PORT):
        url = f"http://{HOST}:{PORT}"
        try:
            with urlopen(url + "/api/system", timeout=3) as response:
                status = json.load(response)
            expected = os.path.normcase(os.path.join(os.path.dirname(os.path.abspath(__file__)), "output"))
            if os.path.normcase(status.get("output_directory", "")) != expected:
                raise ValueError("a different application is using the port")
            if args.restart:
                for endpoint in ("/api/jobs", "/api/collage/jobs", "/api/downloader/jobs", "/api/dubbing/jobs"):
                    try:
                        with urlopen(url + endpoint, timeout=3) as response:
                            jobs = json.load(response)
                    except HTTPError as error:
                        # Older Studio versions do not have dubbing jobs yet.
                        if endpoint == "/api/dubbing/jobs" and error.code == 404:
                            continue
                        raise
                    if any(job.get("status") in ("queued", "processing", "cancelling") for job in jobs):
                        print("[launch] Studio has active jobs. Keeping them running and opening the dashboard.")
                        webbrowser.open(url)
                        return
                free_port(PORT)
                if _port_in_use(PORT):
                    raise RuntimeError("the previous Studio instance could not be stopped")
            else:
                print("[launch] Studio is already running. Opening its existing dashboard.")
                if status.get("code_stale"):
                    print("[launch] Code changes are available. When jobs finish, run: python run_dashboard.py --restart")
                webbrowser.open(url)
                return
        except Exception as exc:
            raise SystemExit(f"[launch] Port {PORT} is occupied; no process was interrupted. {exc}") from exc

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
