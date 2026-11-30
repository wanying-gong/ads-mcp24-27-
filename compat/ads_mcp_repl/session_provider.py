"""Publish an authenticated local RPyC endpoint inside an ADS interpreter.

The GUI addon owns this module's lifecycle. TLS-PSK preserves the ADS 2027
registry contract; Unix sockets support interpreters without TLS-PSK APIs.
No MCP implementation or ADS 2027 private module is required in the GUI.
"""

from __future__ import annotations

import atexit
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import ssl
import threading
from typing import Any

from secure_files import private_directory, unix_socket_path, write_private

_log = logging.getLogger(__name__)
_lock = threading.RLock()
_fallback_lock = threading.RLock()
_provider = None


def _session_dir() -> Path:
    return Path.home() / "hpeesof/de/sessions"


def _keys_dir() -> Path:
    return _session_dir() / "keys"


def _execute_on_main_thread(operation):
    if threading.current_thread() is threading.main_thread():
        return operation()
    try:
        import _pde_app
        invoke = getattr(getattr(_pde_app, "ui", None), "execute_in_main_thread", None)
    except ImportError:
        invoke = None
    if invoke is None:
        with _fallback_lock:
            return operation()
    completed = threading.Event()
    outcome = []

    def deliver():
        try:
            outcome.append((True, operation()))
        except BaseException as error:
            outcome.append((False, error))
        finally:
            completed.set()

    invoke(deliver)
    completed.wait()
    success, value = outcome[0]
    if not success:
        raise value
    return value


_call_on_main_thread = _execute_on_main_thread


def _get_workspace_info() -> tuple[str, str]:
    try:
        from keysight.ads import de
        workspace = de.active_workspace()
        return (str(workspace.path), workspace.path.name) if workspace else ("", "")
    except Exception:
        return "", ""


def _ads_version() -> str:
    root = os.environ.get("HPEESOF_DIR")
    if root:
        try:
            for line in (Path(root) / "config/de_ver.cfg").read_text().splitlines():
                key, separator, value = line.partition("=")
                if separator and key.strip() == "VERSION":
                    return value.strip()
        except OSError:
            pass
    try:
        from keysight.ads import de
        return str(de.version())
    except Exception:
        return "unknown"


def _service():
    import rpyc

    class MainThreadService(rpyc.SlaveService):
        def on_connect(self, connection):
            super().on_connect(connection)
            dispatch = connection._dispatch_request
            connection._dispatch_request = lambda sequence, args: _execute_on_main_thread(
                lambda: dispatch(sequence, args))

    return MainThreadService


def _receive_exact(channel: socket.socket, size: int) -> bytes:
    parts = bytearray()
    while len(parts) < size:
        fragment = channel.recv(size - len(parts))
        if not fragment:
            raise EOFError("Authentication channel closed")
        parts.extend(fragment)
    return bytes(parts)


class SessionProvider:
    """One endpoint, credential and registry record with a single owner."""

    def __init__(self, port: int, transport: str, workspace: tuple[str, str], version: str):
        from rpyc.utils.authenticators import AuthenticationError
        from rpyc.utils.server import ThreadedServer

        self.transport = transport
        self.host = socket.gethostname().lower()
        self.pid = os.getpid()
        self.version = version
        self.secret = secrets.token_bytes(32)
        self.endpoint = None
        self.server = None
        self.record = _session_dir() / f"{self.host}-{self.pid}.json"
        self.key = None
        self._owned_paths = set()
        private_directory(_session_dir())
        private_directory(_keys_dir())
        if self.record.exists():
            raise RuntimeError(f"This process already has a provider record: {self.record}")

        def authenticate(channel):
            channel.settimeout(30)
            try:
                if transport == "tls_psk":
                    secure = context.wrap_socket(channel, server_side=True)
                else:
                    nonce = secrets.token_bytes(32)
                    channel.sendall(nonce)
                    proof = _receive_exact(channel, 32)
                    expected = hmac.digest(self.secret, nonce, hashlib.sha256)
                    if not hmac.compare_digest(proof, expected):
                        raise PermissionError("Invalid local credential")
                    channel.sendall(b"\x01")
                    secure = channel
                secure.settimeout(None)
                return secure, None
            except (OSError, ValueError, EOFError) as error:
                channel.close()
                raise AuthenticationError(str(error)) from error

        try:
            options = {"authenticator": authenticate, "protocol_config": {"allow_all_attrs": True}}
            if transport == "named_pipe":
                from pipe_transport import PipeServer
                self.port = 0
                self.key = _keys_dir() / f"{self.host}-{self.pid}.key"
                self.server = PipeServer(self.key, self.secret, _service())
            elif transport == "tls_psk":
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
                context.set_psk_server_callback(lambda identity: self.secret, "ads-rpyc")
                self.server = ThreadedServer(_service(), hostname="127.0.0.1", port=port, **options)
                self.port = int(self.server.port)
                self.key = _keys_dir() / f"{self.host}-{self.port}.key"
            else:
                self.port = 0
                self.key = _keys_dir() / f"{self.host}-{self.pid}.key"
                self.endpoint = unix_socket_path(self.key)
                private_directory(self.endpoint.parent)
                # A new provider never removes an endpoint belonging to a previous instance.
                self.server = ThreadedServer(_service(), socket_path=str(self.endpoint), **options)
                self._owned_paths.add(self.endpoint)
                os.chmod(self.endpoint, 0o600)
            write_private(self.key, self.secret)
            self._owned_paths.add(self.key)
            self.thread = threading.Thread(target=self.server.start, name="adsmcp-provider", daemon=True)
            self.thread.start()
            self.publish(workspace)
        except BaseException:
            self.close()
            raise

    def publish(self, workspace: tuple[str, str]) -> None:
        payload = dict(schema_version=1, id=self.pid, pid=self.pid, host=self.host, exposed=False,
                       workspace_path=workspace[0], workspace_name=workspace[1],
                       rpyc_port=self.port, version=self.version)
        if self.transport != "tls_psk":
            payload.update(transport=self.transport, impl="ads-mcp-classic")
        write_private(self.record, json.dumps(payload, indent=2).encode("utf-8"))
        self._owned_paths.add(self.record)

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
        for path in self._owned_paths:
            path.unlink(missing_ok=True)
        self._owned_paths.clear()


def start_server(*, port: int = 0, transport: str | None = None) -> int:
    """Start once; auto-select a private Unix endpoint when TLS-PSK is unavailable."""
    global _provider
    selected = transport or os.environ.get("ADS_MCP_TRANSPORT", "auto")
    if selected == "auto":
        selected = "tls_psk" if hasattr(ssl.SSLContext, "set_psk_server_callback") else ("named_pipe" if os.name == "nt" else "unix_token")
    if selected not in {"tls_psk", "unix_token", "named_pipe"}:
        raise ValueError(f"Unsupported provider transport: {selected}")
    if selected == "unix_token" and os.name != "posix":
        raise NotImplementedError("unix_token requires Unix domain sockets")
    if selected == "named_pipe" and os.name != "nt":
        raise NotImplementedError("named_pipe requires Windows")
    # ADS calls happen before acquiring the lifecycle lock, including on watcher threads.
    workspace, version = _execute_on_main_thread(lambda: (_get_workspace_info(), _ads_version()))
    with _lock:
        if _provider is None:
            _provider = SessionProvider(port, selected, workspace, version)
        return _provider.port


def update_discovery(*, workspace_info: tuple[str, str] | None = None) -> None:
    workspace = workspace_info if workspace_info is not None else _execute_on_main_thread(_get_workspace_info)
    with _lock:
        if _provider is not None:
            _provider.publish(workspace)


def stop_server() -> None:
    global _provider
    with _lock:
        provider, _provider = _provider, None
    if provider is not None:
        provider.close()


atexit.register(stop_server)
