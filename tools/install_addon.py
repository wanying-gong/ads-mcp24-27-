#!/usr/bin/env python3
"""Register / unregister the ads_mcp_bridge addon — **config-loss safe by design**.

Target file (default): ``$HOME/hpeesof/config/eesof_addons.xml`` — the ADS
*user* addon registry.  The install
directory is never touched.

Safety rules implemented here (operator requirement: never lose existing ADS
configuration):

1. ``status`` is read-only and is the default action — inspecting never writes.
2. ``install`` is a **no-op when the entry is already correct** (byte-identical
   XML), so repeated runs do not churn the file.
3. before any write: a timestamped backup ``<file>.bak-<UTC>`` is created and
   **never overwritten** (existing backups are left alone).
4. the write is atomic (tmp file in the same dir + ``os.replace``), preserving
   the original file mode.
5. after the write the file is **re-parsed and every pre-existing addon is
   verified to still be present with the same Name/FilePath/Enabled**; on any
   mismatch the backup is restored and the command fails.
6. ``--dry-run`` prints the resulting XML without writing.

Usage:
    tools/install_addon.py status
    tools/install_addon.py install --dry-run
    tools/install_addon.py install
    tools/install_addon.py uninstall
    tools/install_addon.py backup
    tools/install_addon.py install --home /tmp/scratch-home   # sandboxed test
    tools/install_addon.py install --bridge <package>/addon/ads_mcp_bridge/__init__.py

``--home`` keys **both** halves of ``status`` — the registry *and* the live-session listing.  It
used to key only the registry and print ``Path.home()``'s sessions next to it, so a sandboxed
``status`` reported two different machines in one screen.

``--bridge`` exists for a release package: ``tools/install_addon.py`` ships inside the tarball
next to ``addon/ads_mcp_bridge/``, where the in-repo default path does not exist.

"""

from __future__ import annotations

import argparse
import difflib
import os
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ADDON_NAME = "ads_mcp_bridge"
BRIDGE_INIT = Path(__file__).resolve().parent.parent / "compat" / "addon" / "ads_mcp_bridge" / "__init__.py"


class RegistryError(RuntimeError):
    pass


def default_registry(home: str | None) -> Path:
    root = resolve_home(home)
    return root / "hpeesof" / "config" / "eesof_addons.xml"


def resolve_home(home: str | None) -> Path:
    """The single HOME every command keys off — registry *and* session registry."""
    return Path(home).expanduser() if home else Path.home()


def home_of(args: argparse.Namespace) -> Path:
    """One key for both halves of a command.

    ``status`` used to honour ``--home`` for ``eesof_addons.xml`` while the live-session listing
    read ``Path.home()`` unconditionally: ``status --home /tmp/scratch`` therefore printed a
    sandbox registry beside the *real* user's session records, which is how an operator
    concludes "the sandbox has a live session" when it has none (and vice versa).
    """
    if getattr(args, "home", None):
        return Path(args.home).expanduser()
    f = getattr(args, "file", None)
    if f:
        parts = Path(f).expanduser().absolute().parts
        if len(parts) >= 3 and parts[-3:-1] == ("hpeesof", "config"):
            return Path(*parts[:-2])
    return Path.home()


def bridge_init(args: argparse.Namespace) -> Path:
    """Where the addon's ``__init__.py`` lives (``--bridge`` for a packaged layout)."""
    b = getattr(args, "bridge", None)
    return Path(b).expanduser().resolve() if b else BRIDGE_INIT


# --------------------------------------------------------------------------- #
# parsing helpers
# --------------------------------------------------------------------------- #


def _parser() -> ET.XMLParser:
    """Parser that keeps comments, so a read-modify-write round-trip cannot
    silently delete the user's annotations in their addon registry."""
    return ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))


def parse(path: Path) -> ET.ElementTree:
    if not path.is_file():
        return ET.ElementTree(ET.Element("EESof_Addons"))
    try:
        return ET.parse(path, parser=_parser())
    except ET.ParseError as exc:
        raise RegistryError(f"{path} is not valid XML: {exc}") from exc


def addons_of(tree: ET.ElementTree) -> list[dict[str, str | None]]:
    return [dict(a.attrib) for a in tree.getroot().findall("Addon")]


def _full_key(a: dict[str, str | None]) -> tuple:
    """Every attribute, so an edit that drops an unmanaged key cannot pass verification."""
    return tuple(sorted((str(k), str(v)) for k, v in a.items()))


def canonical(a: dict[str, str | None]) -> tuple:
    return (a.get("Name"), a.get("FilePath"), a.get("Enabled"), a.get("Hidden"))


def serialize(tree: ET.ElementTree) -> str:
    """Normalise to one entry per line, 4-space indent, trailing newline.

    ElementTree keeps whatever whitespace the source had, so we rewrite the
    inter-node text deterministically — this keeps diffs readable and makes the
    "already registered, no change" check meaningful.
    """
    root = tree.getroot()
    children = list(root)
    if not children:
        return '<?xml version="1.0" ?>\n<EESof_Addons>\n</EESof_Addons>\n'
    root.text = "\n    "
    for i, child in enumerate(children):
        child.tail = "\n" if i == len(children) - 1 else "\n    "
    body = ET.tostring(root, encoding="unicode").strip()
    return f'<?xml version="1.0" ?>\n{body}\n'


# --------------------------------------------------------------------------- #
# backup / write
# --------------------------------------------------------------------------- #


def backup(path: Path) -> Path | None:
    if not path.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    dest = path.with_name(path.name + f".bak-{stamp}")
    n = 0
    while dest.exists():                     # never clobber an existing backup
        n += 1
        dest = path.with_name(path.name + f".bak-{stamp}-{n}")
    shutil.copy2(path, dest)
    return dest


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_status(args: argparse.Namespace) -> int:
    reg = Path(args.file) if args.file else default_registry(args.home)
    print(f"registry: {reg}")
    if not reg.is_file():
        print("  (file does not exist — ADS has no user addons registered yet)")
    else:
        before = addons_of(parse(reg))
        print(f"  {len(before)} addon(s):")
        for a in before:
            mark = "★" if a.get("Name") == ADDON_NAME else " "
            exists = ""
            fp = a.get("FilePath")
            if fp:
                exists = "" if Path(fp).expanduser().is_file() else "  [FilePath MISSING!]"
            print(f"  {mark} {a.get('Name'):<32} Enabled={a.get('Enabled')}{exists}")
            if a.get("Name") == ADDON_NAME:
                print(f"    FilePath={fp}")
    # live state, which is independent of registration — but belongs to the SAME HOME we just
    # read the registry from, never to whatever Path.home() happens to be.
    home = home_of(args)
    sess_dir = home / "hpeesof" / "de" / "sessions"
    sess = sorted(sess_dir.glob("*.json")) if sess_dir.is_dir() else []
    print(f"live session records: {len(sess)}  ({sess_dir})")
    for s in sess:
        print(f"  {s.name}")
    bridge = bridge_init(args)
    if not bridge.is_file():
        print(f"WARNING: addon source missing: {bridge}")
        return 1
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    reg = Path(args.file) if args.file else default_registry(args.home)
    if not reg.is_file():
        print(f"nothing to back up: {reg} does not exist")
        return 0
    dest = backup(reg)
    print(f"backup written: {dest}")
    return 0


def _install(args: argparse.Namespace) -> int:
    reg = Path(args.file) if args.file else default_registry(args.home)
    tree = parse(reg)
    before = addons_of(tree)
    bridge = bridge_init(args)
    entry = {"Name": ADDON_NAME, "FilePath": str(bridge), "Enabled": "0" if args.disabled else "1"}
    existing = next((a for a in before if a.get("Name") == ADDON_NAME), None)

    if existing is not None and all(existing.get(k) == v for k, v in entry.items()):
        print(f"already registered, no change needed: {reg}")
        return 0

    new_tree = parse(reg) if reg.is_file() else ET.ElementTree(ET.Element("EESof_Addons"))
    root = new_tree.getroot()
    node = root.find('Addon[@Name="%s"]' % ADDON_NAME)
    if node is None:
        node = ET.SubElement(root, "Addon")
    # Write the three keys this tool owns; keep every other attribute. The old
    # ``node.attrib.clear()`` silently deleted whatever else the entry carried — ADS addon
    # entries legitimately carry Hidden / Vendor / MenuPath / Icon, so re-running `install`
    # rewrote the user's (or another vendor's) entry into a different addon. Unchanged keys are
    # not re-added either, so a byte-identical re-install still reports "no change needed".
    for k, v in entry.items():
        node.set(k, v)
    text = serialize(new_tree)

    if args.dry_run:
        current = reg.read_text(encoding="utf-8") if reg.is_file() else ""
        print("--- dry run: resulting file ---")
        sys.stdout.writelines(difflib.unified_diff(
            current.splitlines(keepends=True), text.splitlines(keepends=True),
            fromfile=str(reg), tofile=str(reg) + " (new)"))
        if not current:
            print(text)
        return 0

    # refuse to install an addon whose source is gone
    if not bridge.is_file():
        raise RegistryError(f"addon source missing: {bridge} (pass --bridge <path/__init__.py)")

    bak = backup(reg)
    print(f"backup: {bak}" if bak else "backup: (no pre-existing file)")
    atomic_write(reg, text)

    # verify: every pre-existing addon still present and unchanged
    after = addons_of(parse(reg))
    # Compare every attribute, not just canonical()'s four: an install that silently dropped
    # Hidden/Vendor/... would have passed the old check, because those keys were never compared.
    after_keys = {_full_key(b) for b in after}
    missing = [a for a in before if _full_key(a) not in after_keys and a.get("Name") != ADDON_NAME]
    if missing:
        if bak:
            shutil.copy2(bak, reg)
        raise RegistryError(
            f"verification FAILED ({len(missing)} addon(s) lost: "
            f"{[m.get('Name') for m in missing]}) — restored from {bak}")
    print(f"registered {ADDON_NAME}; {len(before)} pre-existing addon(s) intact → {reg}")
    print("NOTE: ADS reads this file at startup — restart ADS for it to take effect.")
    return 0


def _uninstall(args: argparse.Namespace) -> int:
    reg = Path(args.file) if args.file else default_registry(args.home)
    if not reg.is_file():
        print(f"nothing to remove: {reg} does not exist")
        return 0
    before = addons_of(parse(reg))
    if not any(a.get("Name") == ADDON_NAME for a in before):
        print(f"not registered, no change needed: {reg}")
        return 0
    tree = parse(reg)
    for node in list(tree.getroot().findall("Addon")):
        if node.get("Name") == ADDON_NAME:
            tree.getroot().remove(node)
    text = serialize(tree)
    if args.dry_run:
        print("--- dry run ---")
        print(text)
        return 0
    bak = backup(reg)
    atomic_write(reg, text)
    after = addons_of(parse(reg))
    lost = [a for a in before if _full_key(a) not in {_full_key(b) for b in after}
            and a.get("Name") != ADDON_NAME]
    if lost or any(a.get("Name") == ADDON_NAME for a in after):
        if bak:
            shutil.copy2(bak, reg)
        raise RegistryError(f"verification FAILED — restored from {bak}")
    print(f"removed {ADDON_NAME}; {len(before) - 1} other addon(s) intact → {reg}")
    return 0


def _sanitise_ld_library_path() -> None:
    """Strip ADS library dirs from LD_LIBRARY_PATH, re-exec if we had to.

    ADS's ``lib/linux_x86_64`` ships its own ``libexpat``; when it is in
    ``LD_LIBRARY_PATH`` the system CPython's ``pyexpat`` binds against it and
    fails with ``undefined symbol: XML_SetHashSalt16Bytes``, which would make
    XML parsing of the registry impossible.  This tool must work no matter how
    the caller's shell is set up, so we clean the environment and re-exec once.
    """
    if os.name == "nt" or os.environ.get("_ADSMCP_INSTALLER_REEXEC"):
        return
    cur = os.environ.get("LD_LIBRARY_PATH", "")
    if not cur:
        return
    parts = [p for p in cur.split(os.pathsep) if p]
    drop_marker = ("/lib/linux_x86_64", "/lib/linux_x86", "/tools/python", "/Licensing/")
    keep = [p for p in parts if not any(m in p for m in drop_marker)]
    if keep == parts:
        return
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(keep)
    os.environ["_ADSMCP_INSTALLER_REEXEC"] = "1"
    print(f"(re-exec with cleaned LD_LIBRARY_PATH: dropped {len(parts) - len(keep)} ADS entries)")
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main(argv: list[str] | None = None) -> int:
    _sanitise_ld_library_path()
    try:
        import xml.parsers.expat  # noqa: F401
    except ImportError as exc:  # pragma: no cover
        print(f"ERROR: cannot load XML parser ({exc}); "
              "run this tool from a shell without ADS directories in LD_LIBRARY_PATH",
              file=sys.stderr)
        return 3

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["status", "install", "uninstall", "backup"], nargs="?", default="status")
    ap.add_argument("--home", help="override HOME (use a scratch home to test without touching your config)")
    ap.add_argument("--file", help="explicit registry path (wins over --home)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--disabled", action="store_true", help="register with Enabled=0")
    ap.add_argument("--bridge", help="path to the ads_mcp_bridge __init__.py to register "
                                     "(default: this repo's compat/addon/ads_mcp_bridge/"
                                     "__init__.py; a release package points it at addon/)")
    args = ap.parse_args(argv)

    try:
        if args.action == "status":
            return cmd_status(args)
        if args.action == "backup":
            return cmd_backup(args)
        if args.action == "install":
            return _install(args)
        return _uninstall(args)
    except RegistryError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
