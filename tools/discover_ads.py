#!/usr/bin/env python3
"""Find ADS installations without running candidates or trusting directory names."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re

PYTHON_WINDOWS = ('tools/python/python.exe', 'tools/python/bin/python.exe',
                  '.tools/python/python.exe', '.tools/bin/python.exe', 'python/python.exe')
PYTHON_POSIX = ('tools/python/bin/python3', '.tools/bin/python3')


def find_python(root: Path, windows: bool | None = None) -> Path | None:
    windows = os.name == 'nt' if windows is None else windows
    return next((root / relative for relative in
                 (PYTHON_WINDOWS if windows else PYTHON_POSIX) if (root / relative).is_file()), None)


BUILD_STAMP = re.compile(r"[0-9]+(?:[._-][A-Za-z0-9]+)*")
PRODUCT_YEAR = re.compile(r"\bADS\s+(20[0-9]{2})\b", re.IGNORECASE)


def installation_metadata(root: Path) -> tuple[str, str]:
    """Read the authoritative build and product from one ADS installation."""
    values = {}
    for line in (root / "config/de_ver.cfg").read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and key in {"VERSION", "PRODUCT"}:
            if key in values and values[key] != value.strip():
                raise ValueError(f"Conflicting {key} entries in {root}/config/de_ver.cfg")
            values[key] = value.strip()
    stamp = values.get("VERSION", "")
    if not BUILD_STAMP.fullmatch(stamp):
        raise ValueError(f"No valid ADS build stamp in {root}/config/de_ver.cfg")
    return stamp, values.get("PRODUCT", "")


def kernel_number(stamp: str) -> str:
    return re.match(r"[0-9]+", stamp)[0] if BUILD_STAMP.fullmatch(stamp) else ""


def product_year(product: str) -> int | None:
    match = PRODUCT_YEAR.search(product)
    return int(match[1]) if match else None


def inspect_installation(root: Path, windows: bool | None = None) -> dict | None:
    root = root.expanduser().resolve()
    try:
        stamp, product = installation_metadata(root)
    except (OSError, ValueError):
        return None
    python = find_python(root, windows)
    if python is None:
        return None
    return {'root': str(root), 'build': stamp, 'product': product, 'python': str(python)}


def registry_roots() -> list[Path]:
    """Inspect user/machine uninstall entries in both registry views, read-only."""
    import winreg
    found = []
    key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as parent:
                    count = winreg.QueryInfoKey(parent)[0]
                    for number in range(count):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, number)) as child:
                                name = str(winreg.QueryValueEx(child, 'DisplayName')[0])
                                if not re.search(r'\bADS\b|Advanced Design System', name, re.I):
                                    continue
                                location = winreg.QueryValueEx(child, 'InstallLocation')[0]
                                if isinstance(location, str) and location.strip():
                                    found.append(Path(os.path.expandvars(location.strip().strip('"'))))
                        except OSError:
                            continue
            except OSError:
                continue
    return found


def discover(*, homes: Path | None = None, roots=(), windows: bool | None = None,
             environment: dict | None = None) -> list[dict]:
    windows = os.name == 'nt' if windows is None else windows
    env = os.environ if environment is None else environment
    candidates = list(map(Path, roots))
    if env.get('HPEESOF_DIR'):
        candidates.append(Path(env['HPEESOF_DIR']))
    home = homes or Path.home()
    try:
        profiles = json.loads((home / '.config/ads-mcp/installations.json').read_text(encoding='utf-8'))
        if isinstance(profiles, dict):
            candidates.extend(Path(value) for value in profiles.values() if isinstance(value, str))
    except (OSError, ValueError):
        pass
    if windows:
        if os.name == 'nt':
            candidates.extend(registry_roots())
        parents = [Path(env[name]) for name in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432') if env.get(name)]
        for parent in parents:
            for vendor in ('Keysight', 'Keysight Technologies', 'Agilent', 'Agilent Technologies'):
                location = parent / vendor
                if location.is_dir():
                    candidates.extend(location.glob('ADS*'))
            candidates.extend(parent.glob('ADS*'))
    else:
        for parent in (Path('/usr/local'), Path('/opt'), Path('/opt/Keysight')):
            candidates.extend(parent.glob('ADS*'))
    found = {}
    for candidate in candidates:
        try:
            entry = inspect_installation(candidate, windows)
        except (OSError, ValueError):
            continue
        if entry:
            found[os.path.normcase(entry['root'])] = entry
    return sorted(found.values(), key=lambda entry: (
        int(kernel_number(entry["build"])),
        tuple((0, int(part)) if part.isascii() and part.isdigit() else (1, part.lower())
              for part in re.split(r"([0-9]+)", entry["build"])),
        entry["root"],
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, action='append', default=[], help='additional candidate root; repeatable')
    args = parser.parse_args()
    print(json.dumps(discover(roots=args.root), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
