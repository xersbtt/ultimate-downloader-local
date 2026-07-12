"""
Ultimate Downloader Local - Batch Cancellation

Cooperative stop support: a module-level cancel flag plus a registry of running
subprocesses (aria2c, megadl). stop_active_downloads() flips the flag and
terminates every registered process; workers poll cancel_requested() so anything
not yet started stays "pending" and in-flight items become
"failed (Cancelled by user)" - both retryable via Resume.

Triggered by Ctrl+C in the CLI and the Stop button in the GUI.
"""
from threading import Lock
from typing import Any, Dict

_cancel_requested = False
_active_procs: Dict[str, Any] = {}  # key -> running subprocess.Popen
_active_procs_lock = Lock()


def cancel_requested() -> bool:
    return _cancel_requested


def stop_active_downloads():
    """Signal cancellation and terminate every registered subprocess."""
    global _cancel_requested
    _cancel_requested = True
    with _active_procs_lock:
        procs = list(_active_procs.values())
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass


def register_proc(key: str, process):
    with _active_procs_lock:
        _active_procs[key] = process


def unregister_proc(key: str):
    with _active_procs_lock:
        _active_procs.pop(key, None)


def reset_cancel_state():
    """Clear the cancel flag and process registry between batches."""
    global _cancel_requested
    _cancel_requested = False
    with _active_procs_lock:
        _active_procs.clear()
