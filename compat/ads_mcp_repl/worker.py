"""Persistent ADS execution worker for the front-end's JSON-lines protocol.

Importing this module has no process-wide side effects. Starting the worker
isolates protocol output from Python and native extensions before running code.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import socket
import sys
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
_REMOTE_SUMMARY_MODULE = "_ads_mcp_workspace_summary"
_SAFE_HOST_RE = re.compile(r"[A-Za-z0-9._:\-\[\]]{1,253}")
# Exception classification follows measured reference behaviour; see docs/DISTRIBUTION.md.
_CONNECTION_LOST_MARKERS = (
    "EOFError", "BrokenPipeError", "ConnectionResetError",
    "ConnectionRefusedError", "TimeoutError", "PingError",
)
HARDENED = os.environ.get("ADS_MCP_HARDENED") == "1"
OUTPUT_LIMIT = 1_000_000 if HARDENED else None
REQUEST_LIMIT = 4 * 1024 * 1024 if HARDENED else None


def _format_exc(error: BaseException) -> str:
    name = type(error).__name__
    return f"{name}: {error}" if str(error) else name


def _is_connection_lost(message: str) -> bool:
    return any(name in message for name in _CONNECTION_LOST_MARKERS)


class Capture(io.StringIO):
    """Capture output; apply an optional operator-selected character budget."""
    def __init__(self):
        super().__init__()
        self.truncated = False

    def write(self, value: str) -> int:
        if OUTPUT_LIMIT is None:
            return super().write(value)
        available = max(0, OUTPUT_LIMIT - self.tell())
        self.truncated |= len(value) > available
        super().write(value[:available])
        return len(value)

    def getvalue(self) -> str:
        value = super().getvalue()
        return value + ("\n[output truncated]\n" if self.truncated else "")


def _sibling_raw_connect():
    dependencies = Path(_HERE).parent.parent / "dependencies"
    if dependencies.is_dir() and str(dependencies) not in sys.path:
        sys.path.insert(0, str(dependencies))
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    from rpyc_client import _raw_connect
    return _raw_connect


def _workspace_summary_source() -> str:
    return (Path(_HERE) / "workspace_summary.py").read_text(encoding="utf-8")


# This runner is installed in the provider's per-connection namespace. A single
# execute dispatch keeps capture, execution and restoration on the Qt thread.
_REMOTE_EXECUTOR = '''
def __ads_mcp_run(source):
    import contextlib, io
    class Capture(io.StringIO):
        def __init__(self):
            super().__init__()
            self.truncated = False
        def write(self, value):
            if __CAPTURE_LIMIT__ is None:
                return super().write(value)
            available = max(0, __CAPTURE_LIMIT__ - self.tell())
            self.truncated |= len(value) > available
            super().write(value[:available])
            return len(value)
        def getvalue(self):
            value = super().getvalue()
            return value + ('\\n[output truncated]\\n' if self.truncated else '')
    output, errors = Capture(), Capture()
    success, error = True, None
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        try:
            exec(source, globals())
        except Exception as failure:
            success = False
            error = str(failure)
    return success, output.getvalue(), errors.getvalue(), error
'''.replace("__CAPTURE_LIMIT__", repr(OUTPUT_LIMIT))


class LocalSessionUnavailable(RuntimeError):
    """The chosen interpreter cannot import the ADS design API."""


class RemoteSessionUnavailable(RuntimeError):
    """The authenticated endpoint cannot provide the required ADS design API."""


class _Session:
    # Reference-compatible initial bindings. The dataset flag must precede its import.
    # Historical implementation provenance remains documented, not claimed clean-room.
    _SEED_IMPORTS: tuple[str, ...] = (
        "import keysight.ads.de as de",
        "import keysight.ads.de.db_uu as db",
        "import keysight.ads.de.tech as tech",
        "import keysight.ads.ael as ael",
        "import keysight.ads.subst as subst",
        "import keysight.ads.util as util",
        "import __main__; __main__.keysight_ads_dataset_dynamic = True",
        "import keysight.ads.dataset as dataset",
    )

    def __init__(self) -> None:
        self.globals: dict[str, Any] = {"__builtins__": __builtins__}
        self._rpyc_conn = None
        self._local_initialized = False
        self._dll_directories = []
        self._remote_summary_ready = False

    @property
    def connected(self) -> bool:
        return self._rpyc_conn is not None

    def _seeded_names(self) -> list[str]:
        return sorted(name for name in ("de", "db", "tech", "ael", "subst", "util", "dataset")
                      if name in self.globals)

    def _seed_local_imports(self) -> list[str]:
        failures = []
        for statement in self._SEED_IMPORTS:
            try:
                exec(statement, self.globals)
            except Exception as error:
                failures.append(f"{statement} -> {_format_exc(error)}")
                if statement == self._SEED_IMPORTS[0]:
                    # Required native initialization failed. Later imports can repeat
                    # the same license checkout; stop this attempt immediately.
                    break
        return failures

    def start_local(self) -> dict:
        from runtime_info import describe, prepare_dll_search
        if self._local_initialized:
            return {"mode": "local", "already": True, "seeded": self._seeded_names(),
                    "runtime": describe(self.globals)}
        if not self._dll_directories:
            self._dll_directories = prepare_dll_search()
        failed = self._seed_local_imports()
        if "de" not in self.globals:
            raise LocalSessionUnavailable(
                f"ADS packages could not be imported by {sys.executable!r}; "
                f"HPEESOF_DIR={os.environ.get('HPEESOF_DIR', '<unset>')!r}. "
                f"Import failures: {'; '.join(failed[:3])}. "
                "Check the selected ADS Python, inherited or explicit license environment, and DISPLAY; retry explicitly after fixing ADS initialization."
            )
        self._local_initialized = True
        return {"mode": "local", "seeded": self._seeded_names(), "failed": failed,
                "runtime": describe(self.globals)}

    def connect(self, *, port: int, host: str | None = None,
                transport: str = "tls_psk", key_path: str | None = None,
                expected_pid: int | None = None) -> dict:
        self.disconnect()
        options = {"port": port, "host": host or socket.gethostname().lower()}
        if transport != "tls_psk" or key_path is not None:
            options.update(transport=transport, key_path=key_path)
        self._rpyc_conn = _sibling_raw_connect()(**options)
        if expected_pid is not None:
            try:
                actual = self._rpyc_conn.eval("__import__('os').getpid()")
                if actual != expected_pid:
                    raise RuntimeError(f"Session identity changed: expected PID {expected_pid}, received {actual}")
            except BaseException:
                self.disconnect()
                raise
        failed, seeded = [], []
        try:
            for statement in self._SEED_IMPORTS:
                try:
                    self._rpyc_conn.execute(statement)
                except Exception as error:
                    if statement == self._SEED_IMPORTS[0]:
                        raise RemoteSessionUnavailable(
                            "The selected ADS process cannot import keysight.ads.de: "
                            f"{_format_exc(error)}. Use its ADS Python environment or a "
                            "compatible external environment with the ADS packages installed."
                        ) from error
                    if _is_connection_lost(_format_exc(error)):
                        raise
                    failed.append(f"{statement} -> {_format_exc(error)}")
                else:
                    if statement.startswith("import keysight."):
                        seeded.append(statement.rsplit(" as ", 1)[-1])
            source = (Path(_HERE) / "runtime_info.py").read_text(encoding="utf-8")
            self._rpyc_conn.execute(
                "__ads_mcp_description = {}\n"
                f"exec({source!r}, __ads_mcp_description)\n"
                "__ads_mcp_runtime_json = __import__('json').dumps(__ads_mcp_description['describe'](globals()))\n"
            )
            runtime = json.loads(self._rpyc_conn.eval("__ads_mcp_runtime_json"))
            self._rpyc_conn.execute("del __ads_mcp_runtime_json, __ads_mcp_description")
        except BaseException:
            self.disconnect()
            raise
        self._remote_summary_ready = False
        return {"mode": "remote", "seeded": sorted(seeded), "failed": failed, "runtime": runtime}

    def disconnect(self) -> None:
        connection, self._rpyc_conn = self._rpyc_conn, None
        self._remote_summary_ready = False
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def _transport_failure(self, error: Exception) -> dict:
        message = _format_exc(error)
        # RPyC 6 uses built-in TimeoutError("result expired") for an expired
        # request. The peer can still finish that call and retain its namespace;
        # this is not a lost socket. Other transport timeouts remain fatal.
        request_expired = isinstance(error, TimeoutError) and error.args == ("result expired",)
        lost = not request_expired and _is_connection_lost(message)
        if lost:
            self.disconnect()
        return dict(success=False, stdout="", stderr="", error=str(error),
                    transport_error=message if lost else "")

    def _execute_remote(self, code: str) -> dict:
        connection = self._rpyc_conn
        try:
            connection.execute(_REMOTE_EXECUTOR + f"\n__ads_mcp_response = __ads_mcp_run({code!r})")
            success, stdout, stderr, error = connection.eval("__ads_mcp_response")
            connection.execute("del __ads_mcp_response")
            response = dict(success=success, stdout=stdout, stderr=stderr, transport_error="")
            if error is not None:
                response["error"] = error
            return response
        except Exception as error:
            return self._transport_failure(error)

    def _execute_local(self, code: str) -> dict:
        output, errors = Capture(), Capture()
        result = {"success": True, "transport_error": ""}
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                exec(code, self.globals)
            except Exception as error:
                result.update(success=False, error=str(error))
        return dict(result, stdout=output.getvalue(), stderr=errors.getvalue())

    def execute(self, code: str) -> dict:
        if self.connected:
            return dict(self._execute_remote(code), mode="remote")
        if self._local_initialized:
            return dict(self._execute_local(code), mode="local")
        return dict(success=False, stdout="", stderr="", mode="idle",
                    error="No active session. Use connect_session or start_local_session.")

    def _ensure_remote_summary_module(self):
        connection = self._rpyc_conn
        if not self._remote_summary_ready:
            source = _workspace_summary_source()
            connection.execute(
                "import sys as __ads_sys, types as __ads_types\n"
                f"__ads_module = __ads_types.ModuleType({_REMOTE_SUMMARY_MODULE!r})\n"
                f"exec({source!r}, __ads_module.__dict__)\n"
                f"__ads_sys.modules[{_REMOTE_SUMMARY_MODULE!r}] = __ads_module\n"
                "del __ads_module, __ads_sys, __ads_types"
            )
            self._remote_summary_ready = True
        return connection.modules[_REMOTE_SUMMARY_MODULE]

    def summary(self) -> dict:
        if not self.connected and not self._local_initialized:
            return dict(success=False, error="No active session. Use connect_session or start_local_session first.")
        try:
            if self.connected:
                serializer = self._ensure_remote_summary_module().to_json
                de = self._rpyc_conn.modules["sys"].modules["keysight.ads.de"]
            else:
                if _HERE not in sys.path:
                    sys.path.insert(0, _HERE)
                from workspace_summary import to_json
                from keysight.ads import de
                serializer = to_json
            workspace = de.active_workspace()
            if workspace is None:
                return dict(success=False, error="No active workspace", transport_error="")
            return dict(success=True, result=serializer(workspace), stdout="", stderr="", transport_error="")
        except Exception as error:
            if self.connected:
                return self._transport_failure(error)
            return dict(success=False, error=str(error), transport_error="")


def _protocol_stream():
    descriptor = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        # A HANDLE is pointer-sized; ctypes' implicit int conversion truncates
        # it in a 64-bit process. Native SDK output must stay off the wire.
        set_handle = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
        set_handle.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
        set_handle.restype = ctypes.c_int
        if not set_handle(-11, msvcrt.get_osfhandle(2)):
            raise OSError(ctypes.get_last_error(), "Cannot route native worker output")
    return os.fdopen(descriptor, "w", encoding="utf-8", buffering=1, newline="\n")


class _Worker:
    def __init__(self) -> None:
        self.session = _Session()
        self.output = None

    def _dispatch(self, request: dict) -> dict:
        identifier = request.get("id", 0)
        method = request.get("method")
        handlers = {
            "connect": lambda: self._connect(identifier, request),
            "disconnect": lambda: self._disconnect(identifier),
            "start_local": lambda: self._start_local(identifier),
            "execute": lambda: self._execute(identifier, request["code"]),
            "workspace_summary": lambda: self._workspace_summary(identifier),
        }
        if method == "shutdown":
            self._shutdown()
            return {"id": identifier, "ok": True}
        if method not in handlers:
            return {"id": identifier, "ok": False, "error": f"Unknown method: {method}"}
        return handlers[method]()

    def _connect(self, identifier: int, request: dict) -> dict:
        port, host = request.get("port"), request.get("host")
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            raise ValueError("'port' must be an integer between 0 and 65535")
        if host is not None and not _SAFE_HOST_RE.fullmatch(str(host)):
            raise ValueError(f"Unacceptable host: {host!r}")
        report = self.session.connect(port=port, host=host, transport=request.get("transport") or "tls_psk",
                                      key_path=request.get("key_path"), expected_pid=request.get("expected_pid"))
        return {"id": identifier, "ok": True, "result": report}

    def _disconnect(self, identifier: int) -> dict:
        self.session.disconnect()
        return {"id": identifier, "ok": True}

    def _start_local(self, identifier: int) -> dict:
        return {"id": identifier, "ok": True, "result": self.session.start_local()}

    def _execute(self, identifier: int, code: str) -> dict:
        if not isinstance(code, str):
            raise ValueError("'code' must be a string")
        return dict(self.session.execute(code), id=identifier, ok=True)

    def _workspace_summary(self, identifier: int) -> dict:
        return dict(self.session.summary(), id=identifier, ok=True)

    def _shutdown(self) -> None:
        self.session.disconnect()

    def _send(self, response: dict) -> None:
        self.output.write(json.dumps(response) + "\n")
        self.output.flush()

    def run(self) -> None:
        self.output = _protocol_stream()
        self._send({"id": 0, "ok": True, "pid": os.getpid()})
        try:
            # JSON-lines uses UTF-8 even when the host pipe has a legacy code
            # page. Read bytes so an optional MiB budget also counts wire bytes.
            source = sys.stdin.buffer
            while True:
                if REQUEST_LIMIT is None:
                    line = source.readline()
                else:
                    line = source.readline(REQUEST_LIMIT + 1)
                if not line:
                    break
                if REQUEST_LIMIT is not None and len(line) > REQUEST_LIMIT:
                    self._send({"id": 0, "ok": False, "error": "Worker request exceeds 4 MiB"})
                    break
                if not line.strip():
                    continue
                request = {}
                try:
                    request = json.loads(line.decode("utf-8"))
                    if not isinstance(request, dict):
                        raise ValueError("Worker request must be an object")
                    reply = self._dispatch(request)
                except Exception as error:
                    identifier = request.get("id", 0) if isinstance(request, dict) else 0
                    reply = {"id": identifier, "ok": False, "error": _format_exc(error)}
                self._send(reply)
                if isinstance(request, dict) and request.get("method") == "shutdown":
                    break
        finally:
            self._shutdown()


if __name__ == "__main__":
    _Worker().run()
