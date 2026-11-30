"""Write release archives without host identities or filesystem timestamps."""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import stat
import tarfile
import time
import zipfile


def source_epoch() -> int:
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    if epoch < 0:
        raise ValueError("SOURCE_DATE_EPOCH must be nonnegative")
    return epoch


def write_tar(source: Path, destination: Path, name: str) -> None:
    epoch = source_epoch()
    with destination.open("wb") as output:
        with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=epoch) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for path in [source, *sorted(source.rglob("*"))]:
                    if path.is_symlink():
                        raise ValueError(f"Archive input must not be a link: {path}")
                    relative = path.relative_to(source)
                    member = name if path == source else f"{name}/{relative.as_posix()}"
                    info = archive.gettarinfo(str(path), arcname=member)
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = epoch
                    info.pax_headers = {}
                    info.mode = 0o755 if info.isdir() or path.stat().st_mode & 0o111 else 0o644
                    if info.isfile():
                        with path.open("rb") as stream:
                            archive.addfile(info, stream)
                    elif info.isdir():
                        archive.addfile(info)
                    else:
                        raise ValueError(f"Archive input is not a regular file: {path}")


def write_zip(source: Path, destination: Path, name: str) -> None:
    # ZIP cannot represent dates before 1980.
    timestamp = time.gmtime(max(source_epoch(), 315532800))[:6]
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Archive input must not be a link: {path}")
            if path.is_file():
                info = zipfile.ZipInfo(f"{name}/{path.relative_to(source).as_posix()}", timestamp)
                info.create_system = 3
                mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
