#!/usr/bin/env python3
"""Protocol proof: a *fake* ADS session provider, no ADS involved.

Implements exactly what `_rpyc_session_provider.py` does (localhost rpyc
SlaveService over TLS 1.3-PSK + discovery JSON + 0600 key file), so that the
stock 2027 `ads-mcp` binary can be pointed at it.  If `ads-mcp` connects and
`execute_python` round-trips, the reverse-engineered wire contract is proven
and the same code can be injected into an old ADS GUI unchanged.

Run:  tools/fake_session_provider.py [--port 0]
Then: python3 tools/probe_mcp.py "$(python3 tools/stock_paths.py ...)" -- list_sessions
      — the stock binary is resolved from the installed ADS tree by tools/stock_paths.py
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import ssl
import sys
import threading
from pathlib import Path

ADS_VERSION = "2026.1-fake"
WORKSPACE = str(Path.home() / "demo" / "Fake_wrk")
WORKSPACE_NAME = "Fake_wrk"


def session_dir() -> Path:
    return Path.home() / "hpeesof" / "de" / "sessions"


def keys_dir() -> Path:
    return session_dir() / "keys"


def write_restricted(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


class _MainThreadStub:
    """Mimics `_pde_app.ui.execute_in_main_thread` with a plain lock so that
    rpyc requests are serialised exactly like the real single-Qt-thread case."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def execute_in_main_thread(self, fn):  # noqa: ANN001
        with self._lock:
            return fn()


def make_slave_service():
    import rpyc

    ui = _MainThreadStub()

    class _FakeAdsSlaveService(rpyc.SlaveService):
        def on_connect(self, conn):
            super().on_connect(conn)
            original = conn._dispatch_request
            conn._dispatch_request = lambda seq, raw: ui.execute_in_main_thread(
                lambda: original(seq, raw)
            )

    return _FakeAdsSlaveService


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep", type=int, default=0, help="seconds to stay up (0 = forever)")
    a = ap.parse_args()

    if "rpyc" not in sys.modules:
        pass
    from rpyc.utils.server import ThreadedServer

    host = socket.gethostname().lower()
    psk = secrets.token_bytes(32)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_psk_server_callback(lambda _identity: psk, "ads-rpyc")

    def authenticator(sock):
        sock.settimeout(30)
        try:
            wrapped = ctx.wrap_socket(sock, server_side=True)
        except (ssl.SSLError, OSError) as exc:
            from rpyc.utils.authenticators import AuthenticationError
            raise AuthenticationError(f"TLS-PSK handshake failed: {exc}") from exc
        wrapped.settimeout(None)
        return wrapped, None

    server = ThreadedServer(
        make_slave_service(),
        hostname="localhost",
        port=a.port,
        authenticator=authenticator,
        protocol_config={"allow_all_attrs": True},
    )
    port = int(server.port)

    kd = keys_dir()
    kd.mkdir(parents=True, exist_ok=True)
    os.chmod(kd, 0o700)
    os.chmod(session_dir(), 0o700)
    key_path = kd / f"{host}-{port}.key"
    write_restricted(key_path, psk)

    pid = os.getpid()
    disc = session_dir() / f"{host}-{pid}.json"
    record = {
        "schema_version": 1,
        "id": pid,
        "host": host,
        "exposed": False,
        "workspace_path": WORKSPACE,
        "workspace_name": WORKSPACE_NAME,
        "rpyc_port": port,
        "version": ADS_VERSION,
        "pid": pid,
    }
    tmp = disc.with_suffix(".json.tmp")
    write_restricted(tmp, json.dumps(record, indent=2).encode())
    os.replace(tmp, disc)

    threading.Thread(target=server.start, daemon=True).start()
    print(f"[fake] pid={pid} port={port} host={host}", flush=True)
    print(f"[fake] discovery={disc}", flush=True)
    print(f"[fake] key={key_path}", flush=True)

    import signal

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        if a.keep:
            stop.wait(a.keep)
        else:
            stop.wait()
    finally:
        try:
            server.close()
        except Exception:
            pass
        disc.unlink(missing_ok=True)
        key_path.unlink(missing_ok=True)
        print("[fake] cleaned up", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
