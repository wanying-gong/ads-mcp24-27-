"""Private registry files shared by the provider and the connection adapter."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile


def unix_socket_path(key: Path) -> Path:
    """Keep long HOME paths within the Unix socket address limit.

    The credential stays in the private HOME registry. Only the endpoint moves
    to a short, owner-only directory; both peers derive its name from the key's
    absolute path without adding another field to the discovery record.
    """
    endpoint = key.with_suffix(".sock")
    if len(os.fsencode(endpoint)) <= 100:
        return endpoint
    identity = hashlib.sha256(os.fsencode(key.absolute())).hexdigest()[:32]
    return Path("/tmp") / f"adsmcp-{os.getuid()}" / f"{identity}.sock"


def private_directory(path: Path) -> None:
    """Create an owner-only directory; refuse links and directories owned by others."""
    if os.name == "nt":
        import windows_security
        windows_security.private_directory(path)
        return
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError(f"Not a real directory: {path}")
    if info.st_uid != os.getuid():
        raise PermissionError(f"Registry directory belongs to another user: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def write_private(path: Path, data: bytes) -> None:
    """Atomically replace a private regular file without following its destination link."""
    private_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and info.st_uid != os.getuid()):
            raise PermissionError(f"Unsafe registry destination: {path}")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            import windows_security
            windows_security.restrict(Path(temporary), directory=False, new_file=True)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def read_private(path: Path, size: int) -> bytes:
    """Read an exact-size owner-only regular file through a checked file descriptor."""
    if os.name == "nt":
        import windows_security
        windows_security.verify(path.parent)
        windows_security.verify(path)
        with path.open("rb") as source:
            data = source.read(size + 1)
        if len(data) != size:
            raise ValueError(f"Expected {size} key bytes in {path}, received {len(data)}")
        return data
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
            or directory.st_mode & 0o077):
        raise PermissionError(f"Key directory must be private and owned by this user: {path.parent}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise PermissionError(f"Key must be an owner-only regular file: {path}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError(f"Expected {size} key bytes in {path}, received {len(data)}")
        return data
    finally:
        os.close(fd)
