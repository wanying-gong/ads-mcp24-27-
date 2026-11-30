#!/usr/bin/env python3
"""Regression tests for the worker's error text and lost-session detection.

Why these exist: the front-end decides "the ADS session went away" versus "your
code raised" by matching exception *names* in the error string
(``ads_protocol::errors::CONNECTION_LOST_MARKERS``). Formatting errors with
``str(exc)`` drops the type name (``BrokenPipeError(32, 'Broken pipe')`` becomes
``"[Errno 32] Broken pipe"``), which silently kills the self-healing path — the
front-end then believes it is still attached to a dead GUI.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "compat" / "ads_mcp_repl"))

import worker  # noqa: E402


class FormatExcTest(unittest.TestCase):
    def test_type_name_is_present(self):
        self.assertEqual(
            "ValueError: boom",
            worker._format_exc(ValueError("boom")),
        )

    def test_no_message_still_names_the_type(self):
        self.assertEqual("TimeoutError", worker._format_exc(TimeoutError()))

    def test_every_marker_survives_formatting(self):
        for name in worker._CONNECTION_LOST_MARKERS:
            exc = type(name, (Exception,), {})("underlying detail")
            text = worker._format_exc(exc)
            self.assertIn(name, text, name)
            self.assertTrue(worker._is_connection_lost(text), f"{name} must be detected as a lost session")

    def test_builtin_connection_errors_are_detected(self):
        cases = [
            BrokenPipeError(32, "Broken pipe"),
            ConnectionResetError(104, "Connection reset by peer"),
            ConnectionRefusedError(111, "Connection refused"),
            EOFError(),
            TimeoutError("timed out"),
        ]
        for exc in cases:
            text = worker._format_exc(exc)
            self.assertTrue(worker._is_connection_lost(text), f"{text!r} must count as connection-lost")

    def test_user_code_errors_are_not_connection_errors(self):
        for exc in [NameError("name 'x' is not defined"), ValueError("boom"), KeyError("k"), AttributeError("no attr")]:
            text = worker._format_exc(exc)
            self.assertFalse(worker._is_connection_lost(text), f"{text!r} must not be treated as a lost session")

    def test_rpyc_ping_error_is_detected(self):
        class PingError(Exception):
            pass

        self.assertTrue(worker._is_connection_lost(worker._format_exc(PingError("no reply"))))


class MarkersMatchRustSideTest(unittest.TestCase):
    """The two copies of the marker list must not drift apart.

    ``mcp/crates/ads-protocol/src/errors.rs`` holds the Rust copy; a mismatch
    means the two halves of the front-end disagree about what a dead session is.
    """

    RUST_LIST_RE = r'"(EOFError|BrokenPipeError|ConnectionResetError|ConnectionRefusedError|TimeoutError|PingError)"'

    def test_same_six_names(self):
        import re

        src = (REPO / "mcp" / "crates" / "ads-protocol" / "src" / "errors.rs").read_text()
        block = src[src.index("CONNECTION_LOST_MARKERS"):]
        block = block[: block.index("];")]
        rust_names = set(re.findall(r'"([A-Za-z]+Error)"', block))
        self.assertEqual(set(worker._CONNECTION_LOST_MARKERS), rust_names)


if __name__ == "__main__":
    unittest.main()
