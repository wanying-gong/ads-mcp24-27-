#!/usr/bin/env python3
"""Keep an ownership witness alive while an ADS launcher replaces itself.

ads_headless.sh starts this process in its own session. It never imports an ADS
package; the selected ADS executable still runs its own interpreter and SDK.
"""

from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys
import time


def group_has_other_processes(group: int, own_pid: int) -> bool:
    for process in Path("/proc").glob("[0-9]*"):
        if process.name == str(own_pid):
            continue
        try:
            fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
            if fields[0] != "Z" and int(fields[2]) == group:
                return True
        except (OSError, ValueError, IndexError):
            continue  # A process may exit during the scan.
    return False


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: supervise_gui.py <ADS executable> [arguments...]")
    process = subprocess.Popen(sys.argv[1:])
    result = process.wait()
    # ADS's launcher can exit while its GUI and helpers continue in this group.
    # Keeping this pid alive prevents the numeric group id from being reused.
    while group_has_other_processes(os.getpgrp(), os.getpid()):
        time.sleep(0.5)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
