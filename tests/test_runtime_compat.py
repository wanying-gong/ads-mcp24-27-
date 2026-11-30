"""Runtime boundaries: filesystem credentials, addon layout and transport interoperability."""

from __future__ import annotations

import importlib.util
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compat/ads_mcp_repl"))
sys.path.insert(0, str(ROOT / "tools"))
import secure_files
import session_provider
import version_probe


class RuntimeBoundaries(unittest.TestCase):
    def test_addon_failure_after_publication_releases_all_started_resources(self):
        spec = importlib.util.spec_from_file_location(
            "rollback_addon", ROOT / "compat/addon/ads_mcp_bridge/__init__.py")
        addon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(addon)
        boot, provider, watcher = Mock(), Mock(), Mock()
        boot.disabled_reason.return_value = None
        boot.prepare.return_value = {"transport": "unix_token", "ads_version": 602}
        boot.record_self_check.side_effect = RuntimeError("self-check write failed")
        provider.start_server.return_value = 0
        with patch.object(addon, "_load_sibling", side_effect={
                "_bootstrap": boot, "_watcher": watcher}.__getitem__), \
             patch.object(addon, "_load_compat", return_value=provider):
            addon.setup_addon(None)
        provider.start_server.assert_called_once()
        watcher.start.assert_called_once_with(provider)
        watcher.stop.assert_called_once()
        provider.stop_server.assert_called_once()
        boot.stop_python_yield.assert_called_once()
        self.assertFalse(addon._state["started"])
        self.assertIsNone(addon._state["port"])
        self.assertIn("self-check write failed", addon._state["error"])

    def test_gui_yield_timer_is_owned_once_and_released_on_shutdown(self):
        spec = importlib.util.spec_from_file_location(
            "yield_bootstrap", ROOT / "compat/addon/ads_mcp_bridge/_bootstrap.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        timers = []
        application = object()

        class Timer:
            def __init__(self, parent):
                self.parent = parent
                self.timeout = SimpleNamespace(connect=lambda callback: None)
                self.running = False
                self.deleted = False
                timers.append(self)

            def setInterval(self, interval):
                self.interval = interval

            def start(self):
                self.running = True

            def stop(self):
                self.running = False

            def deleteLater(self):
                self.deleted = True

        sdk = SimpleNamespace(de=SimpleNamespace(version=lambda: 602))
        modules = {"keysight": SimpleNamespace(ads=sdk), "keysight.ads": sdk,
                   "PySide2.QtCore": SimpleNamespace(QTimer=Timer),
                   "PySide2.QtWidgets": SimpleNamespace(
                       QApplication=SimpleNamespace(instance=lambda: application))}
        with patch.dict(sys.modules, modules):
            bootstrap.start_python_yield()
            bootstrap.start_python_yield()
            self.assertEqual(len(timers), 1)
            self.assertIs(timers[0].parent, application)
            self.assertTrue(timers[0].running)
            bootstrap.stop_python_yield()
            bootstrap.stop_python_yield()
            self.assertFalse(timers[0].running)
            self.assertTrue(timers[0].deleted)
            self.assertIsNone(bootstrap._python_yield_timer)
            # Other releases must not import the older Qt binding at all.
            modules["PySide2.QtCore"] = None
            with patch.dict(sys.modules, modules):
                for kernel in (623, 641, 650):
                    sdk.de.version = lambda: kernel
                    bootstrap.start_python_yield()
            self.assertEqual(len(timers), 1)

    def test_addon_self_check_refuses_a_linked_session_directory(self):
        spec = importlib.util.spec_from_file_location("bootstrap_probe_test",
            ROOT / "compat/addon/ads_mcp_bridge/_bootstrap.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "unrelated"
            target.mkdir(mode=0o755)
            target.chmod(0o755)
            linked = Path(directory) / "sessions"
            linked.symlink_to(target)
            with patch.object(session_provider, "_session_dir", return_value=linked):
                report = bootstrap._probe_session_dir(session_provider)
            self.assertIn("error", report)
            self.assertEqual(target.stat().st_mode & 0o777, 0o755)
            self.assertEqual(list(target.iterdir()), [])

    def test_private_write_refuses_a_symlink_without_changing_its_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.write_text("unchanged")
            link = Path(directory) / "key"
            link.symlink_to(target)
            with self.assertRaises(PermissionError):
                secure_files.write_private(link, b"secret")
            self.assertEqual(target.read_text(), "unchanged")

    def test_private_key_requires_correct_permissions_and_size(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            secure_files.write_private(key, b"k" * 32)
            self.assertEqual(secure_files.read_private(key, 32), b"k" * 32)
            key.chmod(0o644)
            with self.assertRaises(PermissionError):
                secure_files.read_private(key, 32)
            key.chmod(0o600)
            key.write_bytes(b"short")
            with self.assertRaises(ValueError):
                secure_files.read_private(key, 32)

    def test_discovery_collects_ads_state_before_taking_the_lifecycle_lock(self):
        calls = []
        class FakeProvider:
            def publish(self, workspace):
                calls.append(workspace)
        def invoke(operation):
            self.assertFalse(session_provider._lock._is_owned())
            return operation()
        with patch.object(session_provider, "_execute_on_main_thread", side_effect=invoke), \
             patch.object(session_provider, "_get_workspace_info", return_value=("/workspace", "workspace")), \
             patch.object(session_provider, "_provider", FakeProvider()):
            thread = threading.Thread(target=session_provider.update_discovery)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [("/workspace", "workspace")])

    def test_supplied_snapshot_does_not_call_ads_again(self):
        with patch.object(session_provider, "_execute_on_main_thread", side_effect=AssertionError), \
             patch.object(session_provider, "_provider", None):
            session_provider.update_discovery(workspace_info=("", ""))

    def test_watcher_restart_does_not_wait_for_a_pending_gui_callback(self):
        spec = importlib.util.spec_from_file_location(
            "lifecycle_watcher", ROOT / "compat/addon/ads_mcp_bridge/_watcher.py")
        watcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watcher)
        pending, release, updated = threading.Event(), threading.Event(), threading.Event()
        class Provider:
            def __init__(self, blocked):
                self.blocked, self.updates = blocked, []
            def _call_on_main_thread(self, operation):
                if self.blocked:
                    pending.set()
                    release.wait(2)
                return operation()
            def _get_workspace_info(self):
                return ("workspace", "workspace")
            def update_discovery(self, *, workspace_info):
                self.updates.append(workspace_info)
                updated.set()
        first, second = Provider(True), Provider(False)
        watcher.start(first)
        self.assertTrue(pending.wait(1))
        old_thread = watcher._thread
        try:
            began = time.monotonic()
            watcher.stop()
            self.assertLess(time.monotonic() - began, 0.2)
            watcher.start(second)
            self.assertTrue(updated.wait(1))
            release.set()
            old_thread.join(1)
            self.assertEqual(first.updates, [])
            self.assertEqual(second.updates, [("workspace", "workspace")])
        finally:
            release.set()
            watcher.stop()

    def test_packaged_addon_finds_its_compat_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            addon = package / "addon/ads_mcp_bridge"
            shutil.copytree(ROOT / "compat/addon/ads_mcp_bridge", addon)
            (package / "compat/ads_mcp_repl").mkdir(parents=True)
            with patch.dict(os.environ, {}, clear=True):
                spec = importlib.util.spec_from_file_location("layout_boot", addon / "_bootstrap.py")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.assertIsNone(module.disabled_reason())
                self.assertEqual(Path(module._COMPAT_DIR), package / "compat/ads_mcp_repl")

    def test_probe_does_not_infer_capabilities_from_python_version(self):
        missing_api = dict(exists=True, has_rpyc=True, de_python_api=False,
                           python_info={"tls_psk_server": True})
        self.assertTrue(version_probe.verdict(missing_api).startswith("UNSUPPORTED"))
        record = dict(exists=True, has_rpyc=True, de_python_api=True, python_info={})
        self.assertTrue(version_probe.verdict(record).startswith("UNKNOWN"))
        record["python_info"]["tls_psk_server"] = False
        self.assertTrue(version_probe.verdict(record).startswith("TIER-B"))

    def test_headless_stop_does_not_signal_a_reused_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tools").mkdir()
            (root / "work").mkdir()
            script = root / "tools/ads_headless.sh"
            shutil.copy2(ROOT / "tools/ads_headless.sh", script)
            bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
            try:
                (root / "work/xvfb-199.pid").write_text(str(bystander.pid))
                result = subprocess.run(["bash", str(script), "stop", "--home", str(root / "home"),
                                         "-d", ":199"], capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIsNone(bystander.poll(), result.stdout)
                self.assertIn("refusing to signal", result.stderr)
            finally:
                bystander.terminate()
                bystander.wait(3)


@unittest.skipUnless(os.environ.get("ADS_MCP_RUN_TRANSPORT_TESTS") == "1",
                     "set ADS_MCP_RUN_TRANSPORT_TESTS=1 to exercise real local sockets")
class LocalTransportIntegration(unittest.TestCase):
    @contextlib.contextmanager
    def working_directory(self, directory):
        previous = os.getcwd()
        try:
            os.chdir(directory)
            yield
        finally:
            os.chdir(previous)

    def exercise(self, transport, long_home=False):
        import rpyc_client
        with tempfile.TemporaryDirectory(prefix="amcp-" + ("x" * 70 if long_home else "")) as directory, \
             self.working_directory(directory), \
             patch.dict(os.environ, {"HOME": directory}), \
             patch.object(session_provider, "_get_workspace_info", return_value=("", "")), \
             patch.object(session_provider, "_ads_version", return_value="test-build"):
            # The wire fixture still hosts a real ADS SDK. Initialise it on this main
            # thread in the owned cwd, before an RPyC request can import it remotely.
            import keysight.ads.de as de
            self.assertTrue(str(de.version()))
            try:
                port = session_provider.start_server(transport=transport)
                provider = session_provider._provider
                record = json.loads(provider.record.read_text())
                self.assertEqual(record["version"], "test-build")
                if transport == "unix_token":
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.settimeout(2)
                        channel.connect(str(provider.endpoint))
                        nonce = channel.recv(32, socket.MSG_WAITALL)
                        proof = hmac.digest(provider.secret, nonce, hashlib.sha256)
                        channel.sendall(proof)
                        self.assertEqual(channel.recv(1), b"\x01")
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.settimeout(2)
                        channel.connect(str(provider.endpoint))
                        fresh = channel.recv(32, socket.MSG_WAITALL)
                        self.assertNotEqual(fresh, nonce)
                        channel.sendall(proof)
                        try:
                            self.assertEqual(channel.recv(1), b"", "replayed proof must not authenticate")
                        except ConnectionResetError:
                            pass
                connection = rpyc_client._raw_connect(port=port, transport=transport,
                                                      key_path=str(provider.key))
                try:
                    connection.execute("answer = 6 * 7")
                    self.assertEqual(connection.eval("answer"), 42)
                    self.assertEqual(connection.eval("__import__('os').getpid()"), os.getpid())
                finally:
                    connection.close()
                from verify_protocol_matrix import Pipe
                environment = dict(os.environ, ADS_MCP_PYTHON=sys.executable,
                                   _ADS_MCP_WORKER_SCRIPT=str(ROOT / "compat/ads_mcp_repl/worker.py"))
                environment.pop("ADS_MCP_RUNTIME", None)
                client = Pipe([str(ROOT / "mcp/target/debug/ads-mcp-classic"), "--no-docs"],
                              environment, "transport-roundtrip")
                try:
                    client.initialize()
                    response = client.request("tools/call", {"name": "connect_session",
                                                              "arguments": {"session_id": os.getpid()}})
                    self.assertFalse(response["result"].get("isError"), response)
                    def execute(code):
                        response = client.request("tools/call", {"name": "execute_python",
                                                                  "arguments": {"code": code}})
                        self.assertFalse(response["result"].get("isError"), response)
                        return json.loads(response["result"]["content"][0]["text"])
                    self.assertTrue(execute("persistent_answer = 42")["success"])
                    self.assertEqual(execute("print(persistent_answer)")["stdout"], "42\n")
                    self.assertFalse(execute("raise TimeoutError('user error')")["success"])
                    self.assertEqual(execute("print(persistent_answer)")["stdout"], "42\n")
                finally:
                    client.close()
                    for stream in (client.proc.stdin, client.proc.stdout, client.proc.stderr):
                        if stream:
                            stream.close()
            finally:
                session_provider.stop_server()
            self.assertFalse(provider.record.exists())
            self.assertFalse(provider.key.exists())

    def test_unix_provider_and_external_client(self):
        self.exercise("unix_token")

    def test_unix_provider_with_a_home_exceeding_the_socket_address_limit(self):
        self.exercise("unix_token", long_home=True)

    @unittest.skipUnless(hasattr(__import__("ssl").SSLContext, "set_psk_client_callback"),
                         "TLS-PSK requires Python 3.13+")
    def test_native_tls_psk_contract(self):
        self.exercise("tls_psk")


if __name__ == "__main__":
    unittest.main()
