"""Atomic local persistence with stat-invalidated, isolated read snapshots."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

_lock = threading.RLock()
_cache = {}


def _snapshot(value):
    """Copy only JSON containers; immutable strings/numbers need no deepcopy."""
    if isinstance(value, dict):
        return {key: _snapshot(item) if isinstance(item, (dict, list)) else item
                for key, item in value.items()}
    if isinstance(value, list):
        return [_snapshot(item) if isinstance(item, (dict, list)) else item for item in value]
    return value


def atomic_write_text(path: Path, content: str) -> None:
    """Publish a complete file, keeping the previous file intact on failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _signature(path: Path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def read_json(path: Path, expected_type):
    """Never convert corrupt history into an empty store that can overwrite it."""
    path = Path(os.path.abspath(path))
    with _lock:
        signature = _signature(path)
        cached = _cache.get(path)
        if cached and cached[0] == signature:
            value = cached[1]
        else:
            try:
                value = json.loads(path.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError) as exc:
                raise RuntimeError(f"Cannot read {path.name}; the original file was preserved. {exc}") from exc
            if not isinstance(value, expected_type):
                raise RuntimeError(f"Invalid {path.name}: expected {expected_type.__name__}; file preserved.")
            _cache[path] = (signature, value)
        return _snapshot(value)


def write_json(path: Path, value) -> None:
    path = Path(os.path.abspath(path))
    with _lock:
        atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2))
        _cache[path] = (_signature(path), _snapshot(value))
