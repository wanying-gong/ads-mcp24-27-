"""The verification client must not cause log-volume deadlocks or hide truncated frames."""

import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from verify_protocol_matrix import Pipe, Timeout, ProtocolViolation


class ProtocolPipe(unittest.TestCase):
    def make_pipe(self, code):
        pipe = Pipe([sys.executable, "-u", "-c", code], dict(os.environ), "pipe-regression")
        self.addCleanup(pipe.close)
        return pipe

    def test_large_stderr_does_not_block_a_response_and_capture_is_bounded(self):
        pipe = self.make_pipe("""
import sys, json
sys.stderr.write('x' * 200000); sys.stderr.flush()
for line in sys.stdin:
    request = json.loads(line)
    print(json.dumps({'jsonrpc':'2.0', 'id': request['id'], 'result': {}}), flush=True)
""")
        self.assertEqual(pipe.request("ping", timeout=2)["result"], {})
        self.assertLessEqual(len(pipe.stderr_text), 65_536)
        self.assertTrue(pipe.stderr_text)

    def test_partial_frame_respects_the_deadline(self):
        pipe = self.make_pipe("import sys,time; sys.stdout.write('{'); sys.stdout.flush(); time.sleep(.3)")
        started = time.monotonic()
        with self.assertRaises(Timeout):
            pipe._read(timeout=.05)
        self.assertLess(time.monotonic() - started, .2)

    def test_notification_stream_does_not_restart_the_deadline(self):
        pipe = self.make_pipe("""
import json, time
for _ in range(30):
    print(json.dumps({'jsonrpc':'2.0','method':'notifications/progress'}), flush=True)
    time.sleep(.01)
""")
        started = time.monotonic()
        with self.assertRaises(Timeout):
            pipe._read(timeout=.05)
        self.assertLess(time.monotonic() - started, .2)

    def test_response_for_another_request_is_not_accepted(self):
        pipe = self.make_pipe("print('{\"jsonrpc\":\"2.0\",\"id\":99,\"result\":{}}', flush=True)")
        with self.assertRaisesRegex(ProtocolViolation, "does not match"):
            pipe.request("ping")
