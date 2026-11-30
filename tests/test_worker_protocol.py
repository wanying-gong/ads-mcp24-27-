"""Exercise the real UTF-8 worker wire without importing or operating an ADS SDK."""

import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compat/ads_mcp_repl"))
import worker


class WorkerWire(unittest.TestCase):
    def test_required_sdk_denial_stops_after_one_import_attempt(self):
        session = worker._Session()
        attempted = []
        def reject(statement, namespace):
            attempted.append(statement)
            raise RuntimeError("license checkout denied")
        with patch("builtins.exec", side_effect=reject):
            failures = session._seed_local_imports()
        self.assertEqual(attempted, [session._SEED_IMPORTS[0]])
        self.assertEqual(len(failures), 1)
        self.assertIn("license checkout denied", failures[0])

    def run_worker(self, payload, *, encoding="latin-1", hardened=False):
        environment = dict(os.environ)
        environment.update(PYTHONIOENCODING=encoding, PYTHONUTF8="0")
        environment.pop("ADS_MCP_HARDENED", None)
        if hardened:
            environment["ADS_MCP_HARDENED"] = "1"
        process = subprocess.run(
            [sys.executable, "-s", str(ROOT / "compat/ads_mcp_repl/worker.py")],
            input=payload,
            capture_output=True,
            env=environment,
            timeout=15,
        )
        self.assertEqual(
            process.returncode, 0, process.stderr.decode("utf-8", "replace")
        )
        replies = [
            json.loads(line.decode("utf-8")) for line in process.stdout.splitlines()
        ]
        self.assertEqual(replies[0]["id"], 0)
        self.assertIs(replies[0]["ok"], True)
        self.assertIsInstance(replies[0]["pid"], int)
        return replies[1:]

    @staticmethod
    def line(request):
        return (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")

    def test_unicode_round_trip_is_independent_of_pipe_code_page(self):
        request = {"id": "请求-😀", "method": "未知方法-电路"}
        payload = self.line(request) + self.line({"id": 2, "method": "shutdown"})
        expected = [
            {
                "id": request["id"],
                "ok": False,
                "error": "Unknown method: " + request["method"],
            },
            {"id": 2, "ok": True},
        ]
        for encoding in ("ascii", "latin-1"):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.run_worker(payload, encoding=encoding), expected)

    def test_invalid_utf8_is_an_error_and_does_not_consume_the_next_request(self):
        payload = b'{"id": 7, "method": "\xff"}\n' + self.line(
            {"id": 8, "method": "shutdown"}
        )
        replies = self.run_worker(payload)
        self.assertEqual(set(replies[0]), {"id", "ok", "error"})
        self.assertEqual(replies[0]["id"], 0)
        self.assertIs(replies[0]["ok"], False)
        self.assertTrue(replies[0]["error"].startswith("UnicodeDecodeError:"))
        self.assertEqual(replies[1], {"id": 8, "ok": True})

    def test_utf16_is_not_accepted_as_the_utf8_wire(self):
        payload = '{"id": 7, "method": "shutdown"}\n'.encode("utf-16-le")
        replies = self.run_worker(payload)
        self.assertTrue(replies)
        self.assertTrue(all(reply["ok"] is False for reply in replies))

    def test_default_mode_keeps_requests_larger_than_four_mib(self):
        payload = self.line(
            {"id": 3, "method": "shutdown", "padding": "界" * (4 * 1024 * 1024 // 3)}
        )
        self.assertGreater(len(payload), 4 * 1024 * 1024)
        self.assertEqual(self.run_worker(payload), [{"id": 3, "ok": True}])

    def test_hardened_budget_counts_wire_bytes_including_the_newline(self):
        limit = 4 * 1024 * 1024
        request = self.line(
            {"id": 4, "method": "shutdown", "padding": "界" * (limit // 6)}
        )
        # Exactly the limit is valid. One extra ASCII whitespace byte crosses
        # the byte budget while staying well below the old character budget.
        exact = request[:-1] + b" " * (limit - len(request)) + b"\n"
        self.assertEqual(len(exact), limit)
        self.assertEqual(self.run_worker(exact, hardened=True), [{"id": 4, "ok": True}])
        oversized = exact[:-1] + b" \n"
        self.assertEqual(
            self.run_worker(oversized, hardened=True),
            [{"id": 0, "ok": False, "error": "Worker request exceeds 4 MiB"}],
        )


class NativeOutputRouting(unittest.TestCase):
    def test_windows_standard_handle_uses_an_explicit_pointer_sized_signature(self):
        # This is an API-boundary double, not native Windows or SDK execution.
        for succeeds in (True, False):
            with self.subTest(succeeds=succeeds):
                set_handle = Mock(return_value=int(succeeds))
                kernel = SimpleNamespace(SetStdHandle=set_handle)
                native_handle = 0x1234567887654321
                with (
                    patch.object(worker.sys, "platform", "win32"),
                    patch.object(worker.sys, "stdout", io.StringIO()),
                    patch.object(worker.os, "dup", return_value=19),
                    patch.object(worker.os, "dup2") as duplicate,
                    patch.object(worker.os, "fdopen", return_value="wire"),
                    patch.dict(
                        sys.modules,
                        {
                            "msvcrt": SimpleNamespace(
                                get_osfhandle=lambda fd: native_handle
                            )
                        },
                    ),
                    patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
                    patch.object(ctypes, "get_last_error", return_value=6, create=True),
                ):
                    if succeeds:
                        self.assertEqual(worker._protocol_stream(), "wire")
                    else:
                        with self.assertRaisesRegex(
                            OSError, "Cannot route native worker output"
                        ):
                            worker._protocol_stream()
                self.assertEqual(set_handle.argtypes, [ctypes.c_ulong, ctypes.c_void_p])
                self.assertIs(set_handle.restype, ctypes.c_int)
                set_handle.assert_called_once_with(-11, native_handle)
                duplicate.assert_called_once_with(2, 1)


if __name__ == "__main__":
    unittest.main()
