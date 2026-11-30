"""ADS Python addon: start the ADS MCP session provider inside the ADS GUI.

This is the *only* thing ADS needs to load for pre-2027 releases to become
visible to an MCP host.  It is deliberately a thin shell: all real logic lives
in ``compat/ads_mcp_repl/`` (the ported provider/worker), so upgrading the
provider never requires touching the ADS addon registry.

ADS addon lifecycle (see docs/DEVELOPMENT.md):
    identify()            -- printed by the Addon Manager
    setup_addon(addon)    -- called on GUI startup, on the Qt main thread
    shutdown_addon(addon) -- called on GUI shutdown

Iron rule: **never let an exception escape back into ADS**.  An addon that
throws makes ADS print ``The ADS Addon "{}" failed to load its boot file`` and
can interfere with startup.  Everything here is wrapped and logged.

Sibling modules (``_bootstrap``/``_watcher``) are loaded by explicit file path
rather than by package-relative import, because ADS's addon loader may exec
this file under a synthetic module name where relative imports break.

Kill switches (highest precedence first):
    ADS_RPYC_DISABLE=1        -- same switch upstream 2027 honours; fully inert
    ADS_MCP_BRIDGE_DISABLE=1  -- bridge-specific
"""

from __future__ import annotations

import importlib.util
import os
import sys
import traceback
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from keysight.ads.de import app

__version__ = "0.1.0"
NAME = "ADS MCP Bridge"


def _resolve_here() -> str:
    """Locate this addon's directory without touching ``__file__``.

    ADS loads addons through ``keysight/ads/de/app/_addon_support.py:load_addon``
    → ``de/_smart_package_support.py:get_smart_package_module``, which execs the
    startup file in a namespace where **``__file__`` is not defined** (verified:
    ADS popped ``NameError: name '__file__' is not defined`` and offered to
    disable the addon).  Anything at module import time must therefore be
    ``__file__``-free, because an exception there becomes a modal dialog in the
    user's ADS session.
    """
    cand = globals().get("__file__") or getattr(globals().get("__spec__"), "origin", None)
    if not cand:
        loader = globals().get("__loader__")
        getter = getattr(loader, "get_filename", None)
        try:
            cand = getter() if callable(getter) else getattr(loader, "path", None)
        except Exception:  # pragma: no cover
            cand = None
    if cand:
        return os.path.dirname(os.path.abspath(str(cand)))
    # Last resort: find the package directory on sys.path.
    for entry in list(sys.path):
        probe = os.path.join(str(entry), NAME.lower())
        if os.path.isfile(os.path.join(probe, "__init__.py")):
            return probe
    return os.getcwd()


_HERE = _resolve_here()
_COMPAT_DIR = os.environ.get("ADS_MCP_BRIDGE_COMPAT",
                        os.path.normpath(os.path.join(_HERE, "..", "..", "ads_mcp_repl")))
if not os.path.isdir(_COMPAT_DIR):
    _COMPAT_DIR = os.path.normpath(os.path.join(_HERE, "..", "..", "compat", "ads_mcp_repl"))

_state: dict[str, Any] = {"started": False, "port": None, "transport": None, "error": None, "here": _HERE}


# --------------------------------------------------------------------------- #
# sibling loading (robust against ADS's synthetic module names)
# --------------------------------------------------------------------------- #


def _load_sibling(name: str, alias: str | None = None):  # noqa: ANN202
    """Load ``<addon dir>/<name>.py`` under an explicitly namespaced module name.

    The ADS GUI process already has hundreds of modules in ``sys.modules``; a
    bare ``_bootstrap``/``session_provider`` name could collide with (or be
    shadowed by) something else in that process, so everything we load is
    prefixed with ``ads_mcp_bridge_``.
    """
    modname = alias or f"ads_mcp_bridge_{name}"
    path = os.path.join(_HERE, f"{name}.py")
    cached = sys.modules.get(modname)
    if cached is not None and getattr(cached, "__file__", None) == path:
        return cached
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


def _load_compat(name: str):  # noqa: ANN202
    """Load ``<compat>/ads_mcp_repl/<name>.py`` under a namespaced module name."""
    for directory in (os.environ.get("ADS_MCP_BRIDGE_DEPENDENCIES"), _COMPAT_DIR):
        if directory and directory not in sys.path:
            sys.path.insert(0, directory)
    modname = f"ads_mcp_bridge_{name}"
    path = os.path.join(_COMPAT_DIR, f"{name}.py")
    cached = sys.modules.get(modname)
    if cached is not None and getattr(cached, "__file__", None) == path:
        return cached
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load compat module {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


# --------------------------------------------------------------------------- #
# addon contract
# --------------------------------------------------------------------------- #


def identify() -> None:
    """Printed by the ADS Addon Manager."""
    print(f"[ads-mcp-bridge] v{__version__} — MCP session provider for pre-2027 ADS")
    print(f"[ads-mcp-bridge] addon:  {_HERE}")
    print(f"[ads-mcp-bridge] compat: {_COMPAT_DIR} ({'present' if os.path.isdir(_COMPAT_DIR) else 'MISSING'})")
    print(f"[ads-mcp-bridge] state:  {_state}")


def setup_addon(addon: "app.Addon") -> None:
    """ADS calls this during GUI startup (on the Qt main thread)."""
    try:
        boot = _load_sibling("_bootstrap")
    except Exception:  # pragma: no cover - broken install
        _emergency_log("cannot import _bootstrap:\n" + traceback.format_exc())
        return

    boot.log("setup_addon: enter")
    boot.stage("enter", addon_version=__version__)

    reason = boot.disabled_reason()
    if reason:
        _state["error"] = reason
        boot.log(f"not starting: {reason}")
        boot.stage("disabled", reason=reason)
        return

    session_provider = None
    watcher = None
    try:
        boot.stage("import_session_provider")
        session_provider = _load_compat("session_provider")

        boot.stage("prepare")
        report = boot.prepare(session_provider)

        boot.start_python_yield()

        boot.stage("start_server")
        port = session_provider.start_server(transport=report["transport"])
        _state.update(started=True, port=port, transport=report["transport"], error=None)

        boot.stage("start_watcher")
        watcher = _load_sibling("_watcher")
        watcher.start(session_provider)
        boot.stage("self_check", port=port)
        boot.record_self_check(port=port, report=report, addon_version=__version__)
        boot.stage("ready", port=port, transport=report["transport"])
        boot.log(f"session provider listening on localhost:{port} "
                 f"(transport={report['transport']}, ads={report.get('ads_version')})")
    except Exception as exc:  # noqa: BLE001
        _state.update(started=False, port=None, transport=None,
                      error=f"{type(exc).__name__}: {exc}")
        # Roll back partial startup, including an endpoint already published
        # before a later self-check failed. Never leave it advertised but inert.
        for cleanup in (getattr(watcher, "stop", None),
                        getattr(session_provider, "stop_server", None),
                        boot.stop_python_yield):
            if cleanup is not None:
                try:
                    cleanup()
                except Exception:  # noqa: BLE001
                    pass
        try:
            boot.log("failed to start:\n" + traceback.format_exc())
        except Exception:  # pragma: no cover
            _emergency_log(traceback.format_exc())


def shutdown_addon(addon: "app.Addon") -> None:
    """ADS calls this on GUI shutdown."""
    try:
        _load_sibling("_watcher").stop()
    except Exception:  # noqa: BLE001
        pass
    try:
        _load_sibling("_bootstrap").stop_python_yield()
    except Exception:  # noqa: BLE001
        pass
    try:
        sp = sys.modules.get("ads_mcp_bridge_session_provider")
        if sp is not None:
            sp.stop_server()
        _state.update(started=False, port=None)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# last-resort helpers that must work even when the compat tree is unusable
# --------------------------------------------------------------------------- #


def _emergency_log(text: str) -> None:
    for line in text.splitlines():
        try:
            print(f"[ads-mcp-bridge] {line}")
        except Exception:  # pragma: no cover
            pass
