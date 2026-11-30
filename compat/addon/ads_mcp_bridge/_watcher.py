"""Keep the discovery record in sync with the live workspace.

Upstream ADS 2027埋点 in ``de/_core/workspace.py`` (open/close →
``update_discovery()``).  Pre-2027 has no such hook, and ADS 2026's
``de/app/callbacks.py`` only offers *design*-level callbacks
(design_modified / design_opened / design_window) — there is no workspace
open/close callback to hang off.  So we poll on a daemon thread.

Polling is cheap and correct here because the MCP front-end re-reads the
directory on every ``list_sessions`` call (no caching upstream), and because
the record is a tiny file written atomically (tmp + os.replace).
"""

from __future__ import annotations

import os
import threading

_INTERVAL_SECONDS = float(os.environ.get("ADS_MCP_BRIDGE_POLL", "2.0"))

_thread: threading.Thread | None = None
_stop = threading.Event()
_stats = {"ticks": 0, "updates": 0, "errors": 0, "last_error": None}
_sp = None  # the loaded session_provider module, injected by the addon


def stats() -> dict:
    return dict(_stats)


def start(session_provider=None) -> None:  # noqa: ANN001
    """Start the watcher.  ``session_provider`` is the module loaded by the
    addon — passed in so there is exactly one provider instance in the GUI
    process (ADS already has a large sys.modules; we never rely on bare-name
    imports reaching the right module)."""
    global _thread, _sp, _stop
    if session_provider is not None:
        _sp = session_provider
    if _sp is None:
        raise RuntimeError("_watcher.start() requires the session_provider module")
    if _thread is not None and _thread.is_alive() and not _stop.is_set():
        return
    _stop = threading.Event()
    _thread = threading.Thread(target=_loop, args=(_stop, _sp), name="ads-mcp-bridge-watcher", daemon=True)
    _thread.start()


def stop(timeout: float = 5.0) -> None:
    global _thread
    _stop.set()
    if _thread is not None:
        # A pending Qt callback needs the GUI thread to return to its event loop.
        if threading.current_thread() is not threading.main_thread():
            _thread.join(timeout)
        _thread = None


def _loop(stop_event=None, sp=None) -> None:
    stop_event = stop_event if stop_event is not None else _stop
    sp = sp if sp is not None else _sp
    assert sp is not None
    last: object = object()  # force an initial update
    while not stop_event.is_set():
        _stats["ticks"] += 1
        try:
            current = sp._call_on_main_thread(lambda: None if stop_event.is_set() else sp._get_workspace_info())
            if stop_event.is_set():
                break
            if current != last:
                sp.update_discovery(workspace_info=current)
                last = current
                _stats["updates"] += 1
        except Exception as exc:  # noqa: BLE001 — the watcher must never die
            _stats["errors"] += 1
            _stats["last_error"] = f"{type(exc).__name__}: {exc}"
        stop_event.wait(_INTERVAL_SECONDS)
