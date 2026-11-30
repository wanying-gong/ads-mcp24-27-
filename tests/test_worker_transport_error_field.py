#!/usr/bin/env python3
"""The worker must say *whose* failure an error is.

Why this exists: the front-end decides "the ADS session went away" versus "your code raised" from
the worker's reply. When it decided that by scanning `error`/`stderr` for exception names, any user
program that raised `TimeoutError` — or a library that merely logged `ConnectionRefusedError` — was
classified as a lost session: the front-end discarded the worker and destroyed the user's REPL
namespace while the GUI sat there perfectly alive.

The fix is a protocol field: `transport_error` is set **only** when the worker's own rpyc call
failed, and is present-but-empty to say "I answered; nothing failed on my side". Both halves matter:
an absent field means an older worker and forces the front-end back onto the weak heuristic, so a
silent regression here costs real sessions. These tests pin both halves and the fact that the Rust
struct actually carries the field.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "compat" / "ads_mcp_repl"))

import worker  # noqa: E402

WIRE_RS = REPO / "mcp" / "crates" / "ads-protocol" / "src" / "wire.rs"


class FakeConn:
    """Stand-in for an rpyc connection: either the round trip works, or it does not."""

    def __init__(self, result=None, raises: Exception | None = None) -> None:
        self._result = result
        self._raises = raises
        self.executed: list[str] = []
        self.closed = False

    def execute(self, code: str) -> None:
        self.executed.append(code)
        if self._raises is not None:
            raise self._raises

    def eval(self, expr: str):
        if self._raises is not None:
            raise self._raises
        return self._result

    def close(self) -> None:
        self.closed = True


def session_with(conn) -> worker._Session:
    session = worker._Session()
    session._rpyc_conn = conn
    return session


class TransportErrorFieldTest(unittest.TestCase):
    def test_a_successful_remote_call_reports_no_transport_failure(self):
        conn = FakeConn(result=(True, "42\n", "", None))
        reply = session_with(conn)._execute_remote("print(6*7)")
        self.assertIn("transport_error", reply)
        self.assertEqual("", reply["transport_error"], "answered: nothing failed on our side")
        self.assertTrue(reply["success"])

    def test_a_user_exception_is_never_a_transport_failure(self):
        """The decisive case: user code raising TimeoutError must not read as a lost session."""
        conn = FakeConn(result=(False, "", "", "TimeoutError: sim did not finish"))
        reply = session_with(conn)._execute_remote("run_sim(timeout=1)")
        self.assertFalse(reply["success"])
        self.assertEqual("", reply["transport_error"])
        self.assertIn("TimeoutError", reply["error"])
        # And the heuristic the front-end falls back to would have got this wrong, which is why
        # the field is mandatory rather than advisory.
        self.assertTrue(
            worker._is_connection_lost(reply["error"]),
            "if this ever becomes False, the field is no longer the only thing preventing "
            "a false 'session lost' — re-examine rather than deleting this assertion",
        )

    def test_a_rpyc_failure_is_reported_as_a_transport_failure(self):
        conn = FakeConn(raises=EOFError("connection closed"))
        session = session_with(conn)
        reply = session._execute_remote("de.active_workspace()")
        self.assertFalse(reply["success"])
        self.assertIn("EOFError", reply["transport_error"], "the marker must survive formatting")
        self.assertTrue(worker._is_connection_lost(reply["transport_error"]))
        self.assertTrue(conn.closed, "a dead link must be dropped, not reused")

    def test_an_expired_request_keeps_the_live_connection_and_namespace(self):
        conn = FakeConn(raises=TimeoutError("result expired"))
        session = session_with(conn)
        reply = session._execute_remote("slow_operation()")
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error"], "result expired")
        self.assertEqual(reply["transport_error"], "")
        self.assertFalse(conn.closed)
        self.assertIs(session._rpyc_conn, conn)
        conn._raises = None
        conn._result = (True, "42\n", "", None)
        self.assertEqual(session._execute_remote("print(answer)")["stdout"], "42\n")

    def test_every_marker_is_classified_when_the_transport_raises(self):
        for name in worker._CONNECTION_LOST_MARKERS:
            exc = type(name, (Exception,), {})("underlying detail")
            conn = FakeConn(raises=exc)
            reply = session_with(conn)._execute_remote("x = 1")
            self.assertIn(name, reply["transport_error"], name)

    def test_a_local_call_has_no_transport_to_lose(self):
        """In-process mode must never be able to claim a lost session."""
        session = worker._Session()
        ok = session._execute_local("x = 1")
        self.assertEqual("", ok["transport_error"])
        bad = session._execute_local("raise TimeoutError('nope')")
        self.assertFalse(bad["success"])
        self.assertEqual("", bad["transport_error"], "there is no transport in local mode")

    def test_the_remote_summary_path_classifies_its_own_rpyc_failure(self):
        """`active_workspace()` is an rpyc call, so its failure *is* a transport failure.

        The message is wrapped (`"active_workspace(): …"`), which would defeat the front-end's
        anchored exception matcher — so the worker has to classify the exception itself and say so.
        """
        connection = FakeConn(raises=EOFError("provider disappeared"))
        handler = worker._Worker()
        handler.session = session_with(connection)
        reply = handler._workspace_summary(7)
        self.assertEqual(reply["id"], 7)
        self.assertFalse(reply["success"])
        self.assertIn("EOFError", reply["transport_error"])
        self.assertTrue(connection.closed)
        self.assertFalse(handler.session.connected)



class FrontEndAgreementTest(unittest.TestCase):
    def test_the_rust_wire_struct_declares_the_field(self):
        """The two sides must not drift apart silently."""
        source = WIRE_RS.read_text(encoding="utf-8")
        self.assertIn("pub transport_error: Option<String>", source)
        self.assertIn(
            "if let Some(t) = self.transport_error.as_deref()",
            source,
            "is_connection_lost must consult transport_error first",
        )

    def test_the_field_is_serialised_under_the_same_name(self):
        import json

        conn = FakeConn(result=(True, "", "", None))
        reply = session_with(conn)._execute_remote("pass")
        self.assertIn("transport_error", json.loads(json.dumps(reply)))


if __name__ == "__main__":
    unittest.main()
