"""A stale persisted launcher/group id must never authorise a signal."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from check_guide_examples import AdsSession


class LauncherIdentity(unittest.TestCase):
    def test_reused_launcher_and_group_records_leave_the_new_process_alive(self):
        artifacts = ROOT / "work/engineering"
        artifacts.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="launcher-identity-", dir=artifacts) as directory:
            home = Path(directory)
            identity = hashlib.sha1(str(home.resolve()).encode()).hexdigest()[:10]
            records = {suffix: ROOT / f"work/ads-{identity}.{suffix}"
                       for suffix in ("pid", "pgid", "members")}
            process = subprocess.Popen(["sleep", "60"], start_new_session=True)
            try:
                ticks = int(Path(f"/proc/{process.pid}/stat").read_text().rsplit(") ", 1)[1].split()[19])
                session = object.__new__(AdsSession)
                session.worker_pid = process.pid
                session.worker_start = str(ticks + 1)
                session._reap_worker()
                self.assertIsNone(process.poll(), "stale worker identity killed the new process")
                for has_group in (False, True):
                    with self.subTest(persisted_group=has_group):
                        records["pid"].write_text(str(process.pid))
                        records["members"].write_text(f"{process.pid} {ticks + 1}\n")
                        if has_group:
                            records["pgid"].write_text(str(process.pid))
                        result = subprocess.run(
                            ["bash", str(ROOT / "tools/ads_headless.sh"), "stop", "--home", str(home),
                             "-d", ":4095"], capture_output=True, text=True, timeout=20)
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn("refusing to signal unverified", result.stderr)
                        self.assertIsNone(process.poll(), "stale process identity killed the new process")
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
                for record in records.values():
                    record.unlink(missing_ok=True)
