"""Portable negative controls plus opt-in native Windows smoke coverage."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'compat/ads_mcp_repl'))
if (ROOT/'work/runtime-dependencies').is_dir():
    sys.path.insert(0, str(ROOT/'work/runtime-dependencies'))
import discover_ads
from pipe_transport import authenticate, ConnectionStream
from multiprocessing import Pipe, AuthenticationError


class InstallationDiscovery(unittest.TestCase):
    def install(self, root, stamp):
        (root / 'config').mkdir(parents=True)
        (root / 'config/de_ver.cfg').write_text(f'VERSION={stamp}\nPRODUCT=ADS test\n')
        python = root / 'tools/python/python.exe'
        python.parent.mkdir(parents=True)
        python.touch()
        return root

    def test_windows_candidates_use_actual_build_not_directory_label(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            one = self.install(base / 'Keysight/ADS2099', '602.update2.2')
            two = self.install(base / 'Keysight/ADS2024', '650.shp')
            # Duplicate candidates must not collapse two different installations of a build.
            three = self.install(base / 'another-install', '650.shp')
            with patch.object(discover_ads, 'registry_roots', return_value=[]):
                entries = discover_ads.discover(
                    homes=base, roots=[one, one, three], windows=True,
                    environment={'ProgramFiles': str(base)},
                )
            self.assertEqual([(entry['build'], Path(entry['root']).name) for entry in entries],
                             [('602.update2.2', 'ADS2099'), ('650.shp', 'ADS2024'), ('650.shp', 'another-install')])
            (two / 'config/de_ver.cfg').write_text('VERSION=../../bad\n')
            self.assertIsNone(discover_ads.inspect_installation(two, windows=True))
            (one / 'tools/python/python.exe').unlink()
            self.assertIsNone(discover_ads.inspect_installation(one, windows=True))

    def test_multiple_installs_require_explicit_choice_without_writing_configuration(self):
        import setup_runtime
        candidates = [{'root':'one'}, {'root':'two'}]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'unused-home'
            with patch.object(setup_runtime, 'discover', return_value=candidates), \
                 self.assertRaises(SystemExit):
                setup_runtime.main(['--home', str(home)])
            self.assertFalse(home.exists())

    def test_registry_inspects_both_hives_and_views_and_filters_unrelated_products(self):
        opened = []
        class Key:
            def __init__(self, name): self.name = name
            def __enter__(self): return self
            def __exit__(self, *args): return False
        def open_key(parent, name, reserved=0, access=0):
            if isinstance(parent, int): opened.append((parent, access))
            return Key(name)
        def value(key, name):
            if name == 'DisplayName': return ('ADS 2025' if key.name == 'ads' else 'Other tool', 1)
            return ('D:/EDA/ADS2025', 1)
        registry = SimpleNamespace(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2,
            KEY_WOW64_64KEY=64, KEY_WOW64_32KEY=32, KEY_READ=1,
            OpenKey=open_key, QueryInfoKey=lambda key: (2,),
            EnumKey=lambda key, number: ['ads', 'other'][number], QueryValueEx=value)
        with patch.dict(sys.modules, {'winreg': registry}):
            roots = discover_ads.registry_roots()
        self.assertEqual(len(roots), 4)
        self.assertEqual(set(opened), {(1, 65), (1, 33), (2, 65), (2, 33)})

    def test_dll_search_retains_handles_and_cleans_up_partial_failure(self):
        import runtime_info
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'bin').mkdir(); (root/'tools/python').mkdir(parents=True)
            handle = Mock()
            loader = Mock(return_value=handle)
            environment = SimpleNamespace(name='nt', environ={'HPEESOF_DIR': directory}, add_dll_directory=loader)
            with patch.object(runtime_info, 'os', environment):
                self.assertEqual(runtime_info.prepare_dll_search(), [handle, handle])
                loader.side_effect = [handle, OSError('DLL directory failed')]
                with self.assertRaises(OSError):
                    runtime_info.prepare_dll_search()
                handle.close.assert_called_once()


class PipeAuthentication(unittest.TestCase):
    def exchange(self, left_key, right_key):
        left, right = Pipe(duplex=True)
        errors = []
        def server():
            try:
                authenticate(left, left_key, server=True)
            except BaseException as error:
                errors.append(error)
            finally:
                left.close()
        worker = threading.Thread(target=server)
        worker.start()
        try:
            authenticate(right, right_key, server=False)
        finally:
            right.close()
            worker.join(5)
        return errors

    def test_mutual_authentication_accepts_only_shared_credential(self):
        self.assertEqual(self.exchange(b'a'*32, b'a'*32), [])
        with self.assertRaises((EOFError, AuthenticationError)):
            self.exchange(b'a'*32, b'b'*32)

    def test_local_pipe_check_rejects_network_and_unknown_results(self):
        import ctypes
        from pipe_transport import require_local_client
        query = Mock(return_value=0)
        with patch.object(ctypes, 'WinDLL', return_value=SimpleNamespace(GetNamedPipeClientComputerNameW=query), create=True), \
             patch.object(ctypes, 'set_last_error', create=True), \
             patch.object(ctypes, 'get_last_error', return_value=229, create=True) as error:
            require_local_client(Mock(fileno=lambda: 123))
            query.return_value = 1  # A returned network computer name is not a local client.
            with self.assertRaises(AuthenticationError):
                require_local_client(Mock(fileno=lambda: 123))
            query.return_value = 0
            error.return_value = 5  # Unknown/access errors must fail closed.
            with self.assertRaises(AuthenticationError):
                require_local_client(Mock(fileno=lambda: 123))

    def test_stream_preserves_rpyc_byte_boundaries(self):
        left, right = Pipe(duplex=True)
        a, b = ConnectionStream(left), ConnectionStream(right)
        try:
            a.write(b'abc')
            a.write(b'def')
            self.assertEqual(b.read(2), b'ab')
            self.assertTrue(b.poll(0))
            self.assertEqual(b.read(4), b'cdef')
        finally:
            a.close(); b.close()

    def test_real_rpyc_frames_work_over_connection_stream(self):
        try:
            import rpyc
        except ModuleNotFoundError as error:
            if error.name != "rpyc":
                raise
            self.skipTest("RPyC is not installed; prepare tools/dependencies.txt for transport coverage")
        from rpyc import SlaveService, VoidService
        from rpyc.utils.factory import connect_stream
        left, right = Pipe(duplex=True)
        errors = []
        def serve():
            connection = None
            try:
                connection = connect_stream(ConnectionStream(left), service=SlaveService)
                connection.serve_all()
            except BaseException as error:
                errors.append(error)
            finally:
                if connection is not None:
                    connection.close()
                left.close()
        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        connection = connect_stream(ConnectionStream(right), service=VoidService)
        try:
            self.assertEqual(connection.root.eval('20+22'), 42)
        finally:
            connection.close()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])


@unittest.skipUnless(os.name == 'posix', 'shell bookkeeping is POSIX-only')
class DeadXvfbClaim(unittest.TestCase):
    def test_stop_removes_dead_claim_without_shared_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            (fixture/'tools').mkdir(); (fixture/'work').mkdir(); (fixture/'home').mkdir()
            script = fixture/'tools/ads_headless.sh'
            shutil.copy2(ROOT/'tools/ads_headless.sh', script)
            home = fixture/'home'
            iid = hashlib.sha1(str(home.resolve()).encode()).hexdigest()[:10]
            claim = fixture/f'work/ads-{iid}.xvfb'
            claim.write_text('999999999 12345\n')
            (fixture/f'work/ads-{iid}.display').write_text(':19999\n')
            result = subprocess.run(['bash', str(script), 'stop', '--home', str(home)],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(claim.exists())


@unittest.skipUnless(os.name == 'nt', 'requires Windows ACL and AF_PIPE APIs')
class NativeWindows(unittest.TestCase):
    def test_private_credentials_enforce_owner_acl(self):
        from secure_files import write_private, read_private
        import windows_security
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory)/'private/session.key'
            write_private(key, b'x'*32)
            self.assertEqual(read_private(key, 32), b'x'*32)
            # Give Users access deliberately; reading must reject it.
            result = subprocess.run(['icacls', str(key), '/grant', '*S-1-5-32-545:R'], capture_output=True)
            self.assertEqual(result.returncode, 0)
            with self.assertRaises(PermissionError):
                read_private(key, 32)
            windows_security.restrict(key, directory=False)

    def test_real_named_pipe_rpyc_round_trip_and_shutdown(self):
        from pipe_transport import PipeServer, connect
        from rpyc import SlaveService, VoidService
        from rpyc.utils.factory import connect_stream
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory)/'key'
            server = PipeServer(key, b'k'*32, SlaveService)
            worker = threading.Thread(target=server.start, daemon=True)
            worker.start()
            connection = None
            try:
                connection = connect_stream(connect(key, b'k'*32), service=VoidService)
                self.assertEqual(connection.root.eval('20+22'), 42)
            finally:
                if connection is not None:
                    connection.close()
                server.close()
                worker.join(5)
            self.assertFalse(worker.is_alive(), 'named pipe accept thread survived shutdown')
