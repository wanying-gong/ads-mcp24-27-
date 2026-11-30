"""Negative controls for the docs-parity harness itself.

Two reproduced false greens live here:

1. `McpClient.tool()` did `result = msg.get("result") or {}` — a server answering with a JSON-RPC
   `error` object produced `(isError=False, text="")`, i.e. every failed request counted as
   *served*. `verify_docs_coverage` (which imports this client) therefore printed
   `served 829 … PASS` for a server that errored on everything. Related: `_recv` swallowed
   unparsable stdout lines (`except JSONDecodeError: continue`), so a chatty or broken server was
   indistinguishable from a silent one.
2. `_version_unique` returned `ours_found=True / other_found=False` when the two corpora shared
   every member name, so both goal-G2 checks passed while measuring nothing.

The client is exercised without a subprocess by stubbing `_send`/`_recv`, so these tests are fast,
offline and license-free.
"""

from __future__ import annotations

import io
import os
import json
import pathlib
import sqlite3
import sys
import tempfile
import types
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import verify_docs_parity as vdp  # noqa: E402


def client_returning(msg: dict) -> vdp.McpClient:
    """An McpClient that replays one canned reply and pretends the handshake happened."""
    c = object.__new__(vdp.McpClient)
    c._id = 0
    c._send = lambda method, params: 1
    c._recv = lambda want: msg
    return c


class JsonRpcErrorsAreErrors(unittest.TestCase):
    def test_error_reply_is_not_counted_as_served(self):
        c = client_returning({"jsonrpc": "2.0", "id": 1,
                              "error": {"code": -32601, "message": "Method not found"}})
        is_err, text = c.tool("get_docs", {"path": "api/x"})
        self.assertTrue(is_err, "a JSON-RPC error must never be reported as a served page")
        self.assertIn("Method not found", text)

    def test_reply_without_result_is_an_error(self):
        c = client_returning({"jsonrpc": "2.0", "id": 1})
        is_err, text = c.tool("get_docs", {"path": "api/x"})
        self.assertTrue(is_err, f"`result` missing used to look like an empty success: {text!r}")
        self.assertIn("no result", text)

    def test_result_that_is_not_an_object_is_an_error(self):
        for result in (None, [], "text", 7):
            with self.subTest(result=result):
                c = client_returning({"jsonrpc": "2.0", "id": 1, "result": result})
                is_err, _text = c.tool("get_docs", {"path": "api/x"})
                self.assertTrue(is_err)

    def test_error_is_true_even_when_content_is_present(self):
        c = client_returning({"jsonrpc": "2.0", "id": 1,
                              "result": {"content": [{"type": "text", "text": "boom"}],
                                         "isError": True}})
        is_err, text = c.tool("get_docs", {"path": "api/x"})
        self.assertTrue(is_err)
        self.assertEqual("boom", text)

    def test_honest_success_still_reads_as_success(self):
        # Positive control: the tightening must not make real pages fail.
        c = client_returning({"jsonrpc": "2.0", "id": 1,
                              "result": {"content": [{"type": "text", "text": '{"kind":"module"}'}]}})
        is_err, text = c.tool("get_docs", {"path": "api/x"})
        self.assertFalse(is_err)
        self.assertEqual({"kind": "module"}, json.loads(text))

    def test_empty_content_list_is_not_a_crash(self):
        c = client_returning({"jsonrpc": "2.0", "id": 1, "result": {"content": []}})
        is_err, text = c.tool("get_docs", {"path": "api/x"})
        self.assertFalse(is_err)
        self.assertEqual("", text)


class GarbageOnStdoutIsFatal(unittest.TestCase):
    def client_with_stdout(self, *lines: str) -> vdp.McpClient:
        c = object.__new__(vdp.McpClient)
        program = "import sys; sys.stdout.write(" + repr("".join(line + "\n" for line in lines)) + ")"
        c.transport = vdp.Pipe([sys.executable, "-c", program], dict(os.environ), "stdout-fixture")
        self.addCleanup(c.transport.close)
        return c

    def test_non_json_line_raises_instead_of_being_dropped(self):
        c = self.client_with_stdout("2026-10-20 11:02:03 INFO serving from /hf" + "s/build")
        with self.assertRaises(vdp.ProtocolError) as ctx:
            c._recv(1)
        self.assertIn("non-JSON on stdout", str(ctx.exception))

    def test_json_scalar_is_rejected(self):
        c = self.client_with_stdout("42")
        with self.assertRaises(vdp.ProtocolError):
            c._recv(1)

    def test_closed_stream_raises(self):
        c = self.client_with_stdout()
        with self.assertRaises(vdp.ProtocolError):
            c._recv(1)

    def test_notifications_are_skipped_and_the_reply_is_returned(self):
        # Positive control: skipping *valid* notifications must still work.
        c = self.client_with_stdout('{"jsonrpc":"2.0","method":"notifications/progress"}',
                                    '{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        msg = c._recv(1)
        self.assertEqual(1, msg["id"])


def corpus_with(members: list[str]) -> pathlib.Path:
    d = pathlib.Path(tempfile.mkdtemp(prefix="ads-parity-corpus-"))
    conn = sqlite3.connect(d / "index.db")
    conn.execute("CREATE TABLE docs (name TEXT, module TEXT, kind TEXT, path TEXT, "
                 "summary TEXT, content TEXT, score INTEGER)")
    conn.executemany("INSERT INTO docs VALUES (?,?,?,?,?,?,?)",
                     [(m, m.rsplit(".", 2)[0], "member", f"docs:api/x/{m}", "", "", 1)
                      for m in members])
    conn.commit()
    conn.close()
    return d


class FakeClient:
    """Answers search_docs with exactly the member names it was given."""

    def __init__(self, *names: str):
        self.names = list(names)
        self.queries: list[str] = []

    def tool(self, name, args):
        self.queries.append(args.get("query", ""))
        hits = [{"name": n, "path": f"docs:api/x/{n}", "kind": "member"} for n in self.names
                if n == args.get("query")]
        return False, json.dumps(hits)


class PerVersionIsolationCannotPassVacuously(unittest.TestCase):
    def test_native_no_results_is_absence_but_tool_failure_is_not(self):
        import shutil
        name = "keysight.example.CurrentAPI"
        ours, other = corpus_with([name]), corpus_with([])
        self.addCleanup(shutil.rmtree, ours)
        self.addCleanup(shutil.rmtree, other)
        absent = types.SimpleNamespace(tool=lambda tool, args:
            (False, f"No results found for '{args['query']}'."))
        result = vdp._version_unique(FakeClient(name), absent, ours, other)
        self.assertTrue(result["ours_found"])
        self.assertFalse(result["other_found"])
        for failed, text in [(False, '{"error":"corpus unavailable"}'), (True, "failed")]:
            broken = types.SimpleNamespace(tool=lambda tool, args, f=failed, t=text: (f, t))
            with self.subTest(failed=failed, text=text), self.assertRaises(vdp.ProtocolError):
                vdp._version_unique(FakeClient(name), broken, ours, other)

    def test_identical_corpora_are_reported_as_unmeasurable(self):
        # The regression: identical member sets returned ours_found=True/other_found=False, so
        # both G2 assertions recorded PASS without measuring anything.
        members = ["keysight.ads.de.Workspace.add_instance", "keysight.ads.de.Library.create"]
        ours, other = corpus_with(members), corpus_with(members)
        out = vdp._version_unique(FakeClient(*members), FakeClient(), ours, other)
        self.assertTrue(out.get("unmeasurable"),
                        f"no unique member must never be a PASS: {out}")
        self.assertIsNone(out["ours_found"], "ours_found=True is exactly the vacuous PASS")
        self.assertIsNone(out["other_found"])

    def test_a_genuinely_unique_member_is_still_measured(self):
        # Positive control: the fix must not turn the one real G2 check into a permanent failure.
        ours = corpus_with(["keysight.ads.de.Workspace.add_instance",
                            "keysight.ads.de.experimental.DesignBuilder"])
        other = corpus_with(["keysight.ads.de.Workspace.add_instance"])
        out = vdp._version_unique(FakeClient("keysight.ads.de.experimental.DesignBuilder"),
                                  FakeClient(), ours, other)
        self.assertFalse(out.get("unmeasurable"), out)
        self.assertEqual("keysight.ads.de.experimental.DesignBuilder", out["name"])
        self.assertTrue(out["ours_found"])
        self.assertFalse(out["other_found"])

    def test_a_unique_member_the_server_cannot_find_is_red(self):
        ours = corpus_with(["keysight.ads.de.Workspace.brand_new_member"])
        other = corpus_with([])
        out = vdp._version_unique(FakeClient(), FakeClient(), ours, other)
        self.assertFalse(out.get("unmeasurable"))
        self.assertFalse(out["ours_found"],
                         "a member we cannot serve must not be recorded as found")


class ChecksAreNotVacuous(unittest.TestCase):
    def test_checks_counts_every_verdict(self):
        c = vdp.Checks()
        c.add("a", True)
        c.add("b", False, "boom")
        self.assertEqual(2, c.n)
        self.assertEqual(["b"], c.failed)

    def test_zero_checks_is_distinguishable_from_zero_failures(self):
        # main() turns this into exit 77 instead of exit 0.
        c = vdp.Checks()
        self.assertEqual(0, c.n)
        self.assertEqual([], c.failed)


if __name__ == "__main__":
    unittest.main()
