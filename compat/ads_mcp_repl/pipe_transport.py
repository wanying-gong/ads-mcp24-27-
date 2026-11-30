"""Authenticated Windows named pipes carrying RPyC byte frames, never pickle.

Connection framing is available in ADS Python 3.10+. Authentication uses our own
fixed SHA-256 exchange so different Python multiprocessing revisions interoperate.
The endpoint is local-only by name; credentials stay in an owner-only ACL directory.
"""
from __future__ import annotations

import hashlib
import hmac
from multiprocessing.connection import Client, Listener
from multiprocessing import AuthenticationError
import os
from pathlib import Path
import secrets
import threading

MAX_FRAME = 1024 * 1024


def pipe_name(key: Path) -> str:
    identity = hashlib.sha256(os.fsencode(os.path.normcase(str(key.absolute())))).hexdigest()
    return r'\\.\pipe\adsmcp-' + identity


def _receive(channel, count=32):
    if not channel.poll(30):
        raise TimeoutError('Named pipe authentication timed out')
    data = channel.recv_bytes(count)
    if len(data) != count:
        raise AuthenticationError('Malformed named pipe authentication message')
    return data


def require_local_client(channel):
    """Reject network pipe clients before authentication or RPyC dispatch."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = kernel.GetNamedPipeClientComputerNameW
    query.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.ULONG]
    query.restype = wintypes.BOOL
    name = ctypes.create_unicode_buffer(256)
    ctypes.set_last_error(0)
    succeeded = query(channel.fileno(), name, ctypes.sizeof(name))
    # ERROR_PIPE_LOCAL is the local-client result. A returned network computer
    # name, unsupported API or any other error cannot establish a local peer.
    if succeeded or ctypes.get_last_error() != 229:
        raise AuthenticationError('Only local Windows named pipe clients are supported')


def authenticate(channel, secret: bytes, *, server: bool):
    """Mutual nonce proof with direction binding; never send the credential."""
    if server:
        nonce = secrets.token_bytes(32)
        channel.send_bytes(nonce)
        client_nonce = _receive(channel)
        proof = _receive(channel)
        if not hmac.compare_digest(proof, hmac.digest(secret, b'client' + nonce + client_nonce, 'sha256')):
            raise AuthenticationError('Invalid named pipe credential')
        channel.send_bytes(hmac.digest(secret, b'server' + client_nonce + nonce, 'sha256'))
    else:
        nonce = _receive(channel)
        client_nonce = secrets.token_bytes(32)
        channel.send_bytes(client_nonce)
        channel.send_bytes(hmac.digest(secret, b'client' + nonce + client_nonce, 'sha256'))
        proof = _receive(channel)
        if not hmac.compare_digest(proof, hmac.digest(secret, b'server' + client_nonce + nonce, 'sha256')):
            raise AuthenticationError('Invalid named pipe server proof')


class ConnectionStream:
    """RPyC Stream interface over bounded send_bytes/recv_bytes messages."""
    MAX_IO_CHUNK = 64 * 1024

    def __init__(self, channel):
        self.channel = channel
        self.buffer = bytearray()

    @property
    def closed(self):
        return self.channel.closed

    def close(self):
        self.channel.close()

    def fileno(self):
        return self.channel.fileno()

    def poll(self, timeout):
        # RPyC passes its Timeout helper as well as numeric timeouts.
        seconds = timeout.timeleft() if hasattr(timeout, 'timeleft') else timeout
        return bool(self.buffer) or self.channel.poll(seconds)

    def read(self, count):
        while len(self.buffer) < count:
            chunk = self.channel.recv_bytes(MAX_FRAME)
            if not chunk:
                raise EOFError('Empty named pipe frame')
            self.buffer.extend(chunk)
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def write(self, data):
        for offset in range(0, len(data), MAX_FRAME):
            self.channel.send_bytes(data[offset:offset + MAX_FRAME])


def connect(key: Path, secret: bytes):
    channel = Client(pipe_name(key), family='AF_PIPE', authkey=None)
    try:
        authenticate(channel, secret, server=False)
        return ConnectionStream(channel)
    except BaseException:
        channel.close()
        raise


class PipeServer:
    """Own a listener and authenticated connections without changing ADS threads."""
    def __init__(self, key: Path, secret: bytes, service):
        self.listener = Listener(pipe_name(key), family='AF_PIPE', authkey=None)
        self.secret, self.service = secret, service
        self.stopped = threading.Event()
        self.clients = set()
        self.lock = threading.Lock()

    def start(self):
        while not self.stopped.is_set():
            try:
                channel = self.listener.accept()
            except (OSError, EOFError):
                break
            with self.lock:
                if self.stopped.is_set():
                    channel.close()
                    break
                self.clients.add(channel)
            threading.Thread(target=self._serve, args=(channel,), daemon=True).start()

    def _serve(self, channel):
        connection = None
        try:
            require_local_client(channel)
            authenticate(channel, self.secret, server=True)
            from rpyc.utils.factory import connect_stream
            connection = connect_stream(ConnectionStream(channel), service=self.service,
                                        config={'allow_all_attrs': True})
            connection.serve_all()
        except (AuthenticationError, OSError, EOFError, TimeoutError):
            pass
        finally:
            if connection is not None:
                connection.close()
            channel.close()
            with self.lock:
                self.clients.discard(channel)

    def close(self):
        self.stopped.set()
        self.listener.close()
        with self.lock:
            for channel in self.clients:
                channel.close()
