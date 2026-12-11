"""Small filesystem helpers shared by state-persistence modules."""

from __future__ import annotations

import os
import threading
import uuid

_ATOMIC_SAVE_LOCK = threading.RLock()

# Windows can refuse MoveFileEx while another handle holds the destination:
# a real-time antivirus scan, a search/sync indexer, or a concurrent reader.
# These are all transient, so the rename is retried instead of losing state.
_REPLACE_ATTEMPTS = 6


def atomic_replace(src: str, dst: str, attempts: int = _REPLACE_ATTEMPTS) -> None:
    """``os.replace`` with retries for transient Windows sharing violations.

    Antivirus scanners and indexers briefly hold handles on files we just wrote;
    on Windows that surfaces as ``PermissionError`` (WinError 32) even though
    nothing is logically wrong. Retry with a short backoff before giving up.
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_error = exc
            if attempt == attempts - 1:
                break
            threading.Event().wait(0.05 * (attempt + 1))
    if last_error is not None:
        raise last_error


def atomic_write_text(path: str, text: str, encoding: str = "utf-8") -> None:
    """Write text to ``path`` atomically, tolerating transient sharing violations.

    The temporary file is created next to the target (same volume, so the rename
    stays atomic) under a unique name, then ``os.replace`` swaps it in via
    :func:`atomic_replace`. A failed temporary file is always cleaned up.

    Raises the last exception if the replace never succeeds; the target file is
    then left untouched, which keeps the previous state readable.
    """
    path = os.path.abspath(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)

    base = os.path.basename(path)
    temp_path = os.path.join(
        directory, f".{base}.{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:8]}.tmp"
    )

    try:
        with open(temp_path, "w", encoding=encoding) as file:
            file.write(text)
            file.flush()
            try:
                os.fsync(file.fileno())
            except OSError:
                # fsync is unavailable or unsupported on some volumes; the write
                # itself already succeeded, so this is not fatal.
                pass

        atomic_replace(temp_path, path)
    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass


def atomic_write_json(path: str, data, encoding: str = "utf-8", **dump_kwargs) -> None:
    """Serialize ``data`` as JSON and write it atomically."""
    import json

    dump_kwargs.setdefault("ensure_ascii", False)
    text = json.dumps(data, **dump_kwargs)
    with _ATOMIC_SAVE_LOCK:
        atomic_write_text(path, text, encoding=encoding)
