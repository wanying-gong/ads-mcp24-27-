#!/usr/bin/env python3
"""Host a controlled provider with the selected ADS SDK (transport smoke tests).

Workspace discovery is fixture metadata; it does not prove a real workspace exists.
The provider loads the actual SDK on the main thread before accepting requests.

Usage:
    <any ADS python >=3.13> tools/start_provider_from_compat.py [--seconds N]
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
COMPAT = HERE / "compat" / "ads_mcp_repl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=0)
    ap.add_argument("--transport", choices=["auto", "tls_psk", "unix_token"], default="auto")
    ap.add_argument("--workspace", default=str(Path.home() / "demo" / "Compat_wrk"))
    a = ap.parse_args()

    sys.path.insert(0, str(COMPAT))
    import keysight.ads.de  # Initialise the real SDK; absence must fail this fixture.
    import session_provider  # noqa: E402

    # Pretend we are a GUI with a workspace open, so the discovery record is
    # populated the same way the real provider fills it from active_workspace().
    ws = Path(a.workspace)

    def _fake_ws_info() -> tuple[str, str]:
        return str(ws), ws.name

    session_provider._get_workspace_info = _fake_ws_info  # type: ignore[assignment]

    port = session_provider.start_server(transport=a.transport)
    pid = os.getpid()
    print(f"[provider] python={sys.version.split()[0]} pid={pid} rpyc_port={port}", flush=True)
    print(f"[provider] compat={COMPAT}", flush=True)

    stop = threading.Event()
    if a.seconds:
        stop.wait(a.seconds)
    else:
        stop.wait()
    session_provider.stop_server()
    print("[provider] stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
