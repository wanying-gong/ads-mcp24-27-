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


def _poll(channel, timeout):
    try:
        return channel.poll(timeout)
    except BrokenPipeError as error:
        raise EOFError('Named pipe peer disconnected') from error


def _receive(channel, count=32):
    if not _poll(channel, 30):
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
        self.close_lock = threading.Lock()

    @property
    def closed(self):
        return self.channel.closed

    def close(self):
        with self.close_lock:
            self.channel.close()

    def fileno(self):
        return self.channel.fileno()

    def poll(self, timeout):
        # RPyC passes its Timeout helper as well as numeric timeouts.
        seconds = timeout.timeleft() if hasattr(timeout, 'timeleft') else timeout
        return bool(self.buffer) or _poll(self.channel, seconds)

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
        self.address = pipe_name(key)
        self.listener = Listener(self.address, family='AF_PIPE', authkey=None)
        self.started = False
        self.secret, self.service = secret, service
        self.stopped = threading.Event()
        self.clients = set()
        self.lock = threading.Lock()

    def start(self):
        with self.lock:
            if self.stopped.is_set():
                return
            self.started = True
        try:
            while not self.stopped.is_set():
                try:
                    channel = self.listener.accept()
                except (OSError, EOFError):
                    break
                with self.lock:
                    if self.stopped.is_set():
                        channel.close()
                        break
                    stream = ConnectionStream(channel)
                    self.clients.add(stream)
                threading.Thread(target=self._serve, args=(stream,), daemon=True).start()
        finally:
            self.listener.close()

    def _serve(self, stream):
        channel = stream.channel
        connection = None
        try:
            require_local_client(channel)
            authenticate(channel, self.secret, server=True)
            from rpyc.utils.factory import connect_stream
            connection = connect_stream(stream, service=self.service,
                                        config={'allow_all_attrs': True})
            connection.serve_all()
        except (AuthenticationError, OSError, EOFError, TimeoutError):
            pass
        finally:
            try:
                if connection is not None:
                    connection.close()
            finally:
                stream.close()
                with self.lock:
                    self.clients.discard(stream)

    def close(self):
        with self.lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            for stream in self.clients:
                stream.close()
            if self.started:
                self._wake_listener()
            else:
                self.listener.close()

    def _wake_listener(self):
        import _winapi

        # Listener.close() cannot cancel the pipe instance already in accept().
        # A one-shot local client wakes it without the retry delay in Client().
        try:
            handle = _winapi.CreateFile(
                self.address, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                0, _winapi.NULL, _winapi.OPEN_EXISTING,
                _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL,
            )
        except FileNotFoundError:
            return  # The listener has already closed.
        except OSError as error:
            if error.winerror != _winapi.ERROR_PIPE_BUSY:
                raise
            # Another client has already connected and will wake accept().
        else:
            _winapi.CloseHandle(handle)
