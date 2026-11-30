"""Self-check + environment preparation for the ads_mcp_bridge addon.

It reports the running ADS release's actual capabilities and refuses missing
required APIs. Optional capabilities remain diagnostic. See
docs/DEVELOPMENT.md for the checklist this implements.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
_COMPAT_DIR = os.environ.get(
    "ADS_MCP_BRIDGE_COMPAT",
    os.path.normpath(os.path.join(_HERE, "..", "..", "ads_mcp_repl")),
)
if not os.path.isdir(_COMPAT_DIR):
    _COMPAT_DIR = os.path.normpath(os.path.join(_HERE, "..", "..", "compat", "ads_mcp_repl"))
_WORK_DIR = os.environ.get(
    "ADS_MCP_BRIDGE_WORK",
    os.path.normpath(os.path.join(_HERE, "..", "..", "..", "work")),
)

_python_yield_timer = None


def start_python_yield() -> None:
    """Let service threads run while the ADS 2024 GUI is idle.

    That release's native event loop retains the Python GIL. A Qt callback on
    the GUI thread periodically releases it for 1 ms; ADS operations still go
    through the provider's main-thread dispatcher. Later releases do not need
    this workaround, and external interpreters never install the timer.
    """
    global _python_yield_timer
    from keysight.ads import de
    if str(de.version()) != "602" or _python_yield_timer is not None:
        return
    from PySide2.QtCore import QTimer
    from PySide2.QtWidgets import QApplication
    application = QApplication.instance()
    if application is None:
        raise RuntimeError("ADS 2024 GUI requires a running QApplication")
    timer = QTimer(application)
    timer.setInterval(100)
    timer.timeout.connect(lambda: time.sleep(0.001))
    timer.start()
    _python_yield_timer = timer


def stop_python_yield() -> None:
    global _python_yield_timer
    if _python_yield_timer is not None:
        _python_yield_timer.stop()
        _python_yield_timer.deleteLater()
        _python_yield_timer = None

# --------------------------------------------------------------------------- #
# kill switches / logging
# --------------------------------------------------------------------------- #


def disabled_reason() -> str | None:
    """Return why the bridge should stay inert, or None to start."""
    if os.environ.get("ADS_RPYC_DISABLE"):
        return "ADS_RPYC_DISABLE is set (upstream kill switch)"
    if os.environ.get("ADS_MCP_BRIDGE_DISABLE"):
        return "ADS_MCP_BRIDGE_DISABLE is set"
    root = os.environ.get("HPEESOF_DIR")
    if root and not os.environ.get("ADS_MCP_BRIDGE_FORCE"):
        native = Path(root) / "tools/python/packages/keysight/ads/_de/remoting"
        if native.is_dir():
            return "This ADS installation provides its native session provider"
    if not os.path.isdir(_COMPAT_DIR):
        return f"compat tree missing at {_COMPAT_DIR}"
    return None


def log(msg: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for line in msg.splitlines():
        text = f"[ads-mcp-bridge {os.getpid()}] {line}"
        try:
            print(text, flush=True)
        except Exception:  # pragma: no cover - GUI may have no stdout
            pass
        try:
            _ensure_work_dir()
            with open(os.environ.get("ADS_MCP_BRIDGE_LOG", os.path.join(_WORK_DIR, "bridge.log")),
                      "a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {text}\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            pass


def stage(name: str, **info: Any) -> None:
    """Record the last reached step.

    A hard crash (C-level abort inside the Qt/ADS libraries) kills the process
    before any buffered log can be flushed, so the stage file -- written and
    fsynced before every risky step -- is what tells us where it died.
    """
    try:
        _ensure_work_dir()
        path = os.path.join(_WORK_DIR, f"bridge-stage-{os.getpid()}.json")
        payload = {"stage": name, "pid": os.getpid(), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        payload.update(info)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        pass


def _ensure_work_dir() -> None:
    Path(_WORK_DIR).mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# preparation / capability probe
# --------------------------------------------------------------------------- #


def _insert_compat_on_path() -> None:
    dependencies = os.environ.get("ADS_MCP_BRIDGE_DEPENDENCIES")
    if not dependencies:
        root = os.environ.get("HPEESOF_DIR")
        configuration = Path.home() / ".config/ads-mcp/bridge.json"
        if root and configuration.is_file():
            profiles = json.loads(configuration.read_text(encoding="utf-8"))
            dependencies = profiles.get(str(Path(root).resolve()), {}).get("dependencies")
    bundled = Path(_COMPAT_DIR).parent.parent / "dependencies"
    if not dependencies and bundled.is_dir():
        dependencies = str(bundled)
    if dependencies and dependencies not in sys.path:
        sys.path.insert(0, dependencies)
    if _COMPAT_DIR not in sys.path:
        sys.path.insert(0, _COMPAT_DIR)


def select_transport() -> str:
    """Pick the provider transport for this interpreter.

    Native TLS uses the interpreter's PSK API. Other supported interpreters
    use the private Unix socket's challenge-response authentication.
    """
    import ssl
    requested = os.environ.get("ADS_MCP_TRANSPORT", "auto")
    if requested in {"tls_psk", "unix_token", "named_pipe"}:
        return requested
    if requested != "auto":
        raise ValueError(f"Unsupported ADS_MCP_TRANSPORT: {requested}")
    ok = hasattr(ssl.SSLContext, "set_psk_server_callback")
    return "tls_psk" if ok else ("named_pipe" if os.name == "nt" else "unix_token")


def _probe_rpyc() -> dict[str, Any]:
    try:
        import rpyc

        return {"ok": True, "version": getattr(rpyc, "__version__", "?")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _probe_qt() -> dict[str, Any]:
    """``_pde_app`` may import outside the GUI without exposing ``ui``."""
    try:
        import _pde_app

        ui = getattr(_pde_app, "ui", None)
        return {
            "module": True,
            "ui": ui is not None,
            "execute_in_main_thread": hasattr(ui, "execute_in_main_thread") if ui is not None else False,
        }
    except Exception as exc:  # noqa: BLE001
        return {"module": False, "error": f"{type(exc).__name__}: {exc}"}


def _probe_ads_de() -> dict[str, Any]:
    out: dict[str, Any] = {"importable": False}
    try:
        from keysight.ads.de import active_workspace, version  # noqa: F401

        out["importable"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        out["de_version"] = version()
    except Exception as exc:  # noqa: BLE001
        out["de_version_error"] = f"{type(exc).__name__}: {exc}"
    try:
        ws = active_workspace()
        out["workspace"] = str(ws.path) if ws is not None else None
    except Exception as exc:  # noqa: BLE001
        out["workspace_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _probe_session_dir(session_provider: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        d = session_provider._session_dir()
        out["path"] = str(d)
        session_provider.private_directory(d)
        keys = session_provider._keys_dir()
        session_provider.private_directory(keys)
        out["dir_mode"] = oct(os.stat(d).st_mode & 0o777)
        out["keys_mode"] = oct(os.stat(keys).st_mode & 0o777)
        probe = d / f".bridge-probe-{os.getpid()}"
        session_provider.write_private(probe, b"x")
        out["probe_mode"] = oct(os.stat(probe).st_mode & 0o777)
        out["writable"] = probe.read_bytes() == b"x"
        probe.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def prepare(session_provider: Any = None) -> dict[str, Any]:
    """Insert the compat tree on sys.path and probe capabilities.

    Returns the self-check report; never raises for a missing optional
    capability -- only for a genuinely unusable interpreter.
    """
    _insert_compat_on_path()
    report: dict[str, Any] = {
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "hpeesof_dir": os.environ.get("HPEESOF_DIR"),
        "compat_dir": _COMPAT_DIR,
        "transport": select_transport(),
    }
    report["rpyc"] = _probe_rpyc()
    report["qt"] = _probe_qt()
    report["ads_de"] = _probe_ads_de()
    report["ads_version"] = report["ads_de"].get("de_version")

    if not report["rpyc"]["ok"]:
        raise RuntimeError(f"rpyc unavailable: {report['rpyc'].get('error')} (TIER-C: vendor rpyc)")
    if not report["ads_de"]["importable"]:
        raise RuntimeError("Required ADS design API unavailable: "
                           f"{report['ads_de'].get('error')}. Use the target ADS Python "
                           "or a compatible environment with its ADS packages installed.")

    report["session_dir"] = _probe_session_dir(session_provider) if session_provider else {"skipped": True}
    return report


def record_self_check(*, port: int, report: dict[str, Any], addon_version: str) -> None:
    """Persist the self-check so it can be inspected from another process."""
    try:
        _ensure_work_dir()
        payload = dict(report)
        payload.update(
            addon_version=addon_version,
            port=port,
            at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        )
        path = os.path.join(_WORK_DIR, f"selfcheck-{os.getpid()}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
        os.replace(tmp, path)
    except OSError:
        pass
