"""Required ADS imports gate a session; optional import failures stay visible."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compat/ads_mcp_repl"))
import worker


class Connection:
    def __init__(self, failed_statement, error):
        self.failed_statement = failed_statement
        self.error = error
        self.closed = False

    def execute(self, statement):
        if statement == self.failed_statement:
            raise self.error

    def close(self):
        self.closed = True

    def eval(self, expression):
        return '{"ads_kernel":"641","api_present":{}}'


class InitializationDiagnostics(unittest.TestCase):
    def connect(self, connection):
        session = worker._Session()
        with patch.object(worker, "_sibling_raw_connect", return_value=lambda **kwargs: connection):
            report = session.connect(port=12345)
        return session, report

    def test_missing_required_de_refuses_and_closes_the_connection(self):
        connection = Connection(worker._Session._SEED_IMPORTS[0], ImportError("no ADS package"))
        with self.assertRaisesRegex(worker.RemoteSessionUnavailable, "keysight.ads.de"):
            self.connect(connection)
        self.assertTrue(connection.closed)

    def test_optional_module_failure_is_reported_without_hiding_available_modules(self):
        connection = Connection(worker._Session._SEED_IMPORTS[1], ImportError("no db_uu"))
        session, report = self.connect(connection)
        self.assertTrue(session.connected)
        self.assertIn("de", report["seeded"])
        self.assertNotIn("db", report["seeded"])
        self.assertIn("no db_uu", report["failed"][0])
        session.disconnect()

    def test_transport_failure_during_optional_import_is_fatal(self):
        connection = Connection(worker._Session._SEED_IMPORTS[2], EOFError("provider stopped"))
        with self.assertRaises(EOFError):
            self.connect(connection)
        self.assertTrue(connection.closed)

    def test_worker_forwards_local_initialization_diagnostics(self):
        handler = worker._Worker()
        report = {"mode": "local", "seeded": ["de"], "failed": ["dataset missing"]}
        with patch.object(handler.session, "start_local", return_value=report):
            self.assertEqual(handler._start_local(7)["result"], report)
