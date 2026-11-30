"""Connect an external worker to an authenticated local ADS provider.

TLS-PSK interoperates with ADS 2027. The unix_token extension uses a private
Unix socket and authenticates before RPyC sees any application bytes.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import socket
import ssl
import stat
from pathlib import Path
from typing import Any

from secure_files import read_private, unix_socket_path

IDENTITY = "ads-rpyc"
KEY_BYTES = 32


def _local_address(host: str | None) -> str:
    accepted = {"", "localhost", "127.0.0.1", "::1",
                socket.gethostname().lower(), socket.getfqdn().lower()}
    if host is not None and host.strip().lower() not in accepted:
        raise ValueError(f"Only local ADS sessions are supported: {host!r}")
    return socket.gethostname().lower()


def _raw_connect(*, port: int, host: str | None = None,
                 transport: str = "tls_psk", key_path: str | None = None) -> Any:
    """Return a classic-style connection without modifying the worker's import system."""
    canonical = _local_address(host)
    import rpyc
    from rpyc.core.stream import SocketStream
    from rpyc.utils.classic import ModuleNamespace
    from rpyc.utils.factory import connect_stream

    registry = Path.home() / "hpeesof/de/sessions"
    secret_path = Path(key_path) if key_path else registry / "keys" / f"{canonical}-{port}.key"
    secret = read_private(secret_path, KEY_BYTES)
    channel = None
    stream = None
    try:
        stream = None
        if transport == "named_pipe":
            if os.name != "nt":
                raise NotImplementedError("named_pipe requires Windows")
            from pipe_transport import connect
            stream = connect(secret_path, secret)
        elif transport == "tls_psk":
            if not hasattr(ssl.SSLContext, "set_psk_client_callback"):
                raise RuntimeError("This worker Python lacks TLS-PSK; use Python 3.13+ or unix_token")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
            context.set_psk_client_callback(lambda hint: (IDENTITY, secret))
            channel = socket.create_connection(("127.0.0.1", port), timeout=30)
            channel = context.wrap_socket(channel, server_hostname="localhost")
        elif transport == "unix_token":
            # The private key path also names the socket, keeping the wire extension small.
            endpoint = unix_socket_path(secret_path)
            directory = endpoint.parent.lstat()
            if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                    or directory.st_mode & 0o077):
                raise PermissionError(f"Unsafe ADS socket directory: {endpoint.parent}")
            info = endpoint.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError(f"Unsafe ADS socket: {endpoint}")
            channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            channel.settimeout(30)
            channel.connect(str(endpoint))
            nonce = bytearray()
            while len(nonce) < 32:
                chunk = channel.recv(32 - len(nonce))
                if not chunk:
                    raise EOFError("ADS provider closed the authentication channel")
                nonce.extend(chunk)
            channel.sendall(hmac.digest(secret, bytes(nonce), hashlib.sha256))
            if channel.recv(1) != b"\x01":
                raise PermissionError("ADS provider rejected the local token")
        else:
            raise ValueError(f"Unsupported ADS transport: {transport}")
        if stream is None:
            channel.settimeout(60)
            stream = SocketStream(channel)
        connection = connect_stream(stream, service=rpyc.VoidService,
                                    config={"allow_all_attrs": True})
        try:
            connection.modules = ModuleNamespace(connection.root.getmodule)
            connection.builtins = connection.modules.builtins
            connection.execute = connection.root.execute
            connection.eval = connection.root.eval
        except BaseException:
            connection.close()
            raise
        return connection
    except BaseException:
        if stream is not None:
            stream.close()
        elif channel is not None:
            channel.close()
        raise
