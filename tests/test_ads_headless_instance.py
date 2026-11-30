"""Regression tests for the session/instance red line in tools/ads_headless.sh and
tools/verify_session.py.

Part 1 — instance isolation in ads_headless.sh.

Three defects were fixed and are pinned here:

1. Per-instance state files (`ads-<pid>.pid`, `ads-headless-<...>.log`) were keyed by the X
   display. Two instances on the same display overwrote each other's files.
2. `stop` killed the recorded launcher pid, but ADS re-execs and that pid usually exits early,
   so `stop` silently stopped nothing.
3. `status`/`stop` discovered DE processes with a global `pgrep -f "portmapper.*-env de_sim"`,
   which reported a *sibling* instance's processes as ours.

A fake ADS root stands in for the real product: `$ADS_ROOT/bin/ads` is a shim that just stays
alive. That keeps these tests off the license server and off the ~2-minute ADS startup, while
still exercising setsid, the process-group record, and the group-based kill.

Part 2 — the `wait`/`start` guards: a registry record only counts if it was created after this
instance's own `start` and its pid is a member of this instance's process group, and a `start`
into a process group that still has live members is refused.

Part 3 — Xvfb reclamation: shared by a display, so it dies with the LAST instance on it, never
the first, and never by a process-name scan.

Part 4 — tools/verify_session.py session selection (explicit session selection). Two fake session
records, one of them carrying the pid of an unrelated live process, and the harness must refuse
or pick the requested one — it must never drive the other. Nothing here starts ADS: the
front-end is a shell script that writes a marker file, so "did the gate reach for a session at
all" is directly observable.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "ads_headless.sh"


def run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                          timeout=timeout)


class FakeAds:
    """A minimal --ads root standing in for the real product.

    Two shapes matter. With ``stays``, ``bin/ads`` becomes the long-lived process. With
    ``reexec`` — the shape real ADS has — ``bin/ads`` exits almost immediately and the surviving
    process is a child whose argv[0] has become ``<root>/bin/hpeesofde`` (the re-exec behaviour
    after re-exec). The second shape is what made the old launcher-pid kill a no-op.
    """

    def __init__(self, shape: str = "stays"):
        assert shape in ("stays", "reexec")
        self.shape = shape

    def __enter__(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="ads-fake-root-"))
        (self.dir / "bin").mkdir()
        (self.dir / "lib" / "linux_x86_64").mkdir(parents=True)
        # The surviving process keeps argv[0] under <root>/bin, like a re-execed hpeesofde, and
        # inherits HOME from the launcher, like the real thing.
        de = self.dir / "bin" / "hpeesofde"
        de.write_text('#!/bin/bash\nexec -a "$HPEESOF_DIR/bin/hpeesofde" sleep 900\n',
                      encoding="utf-8")
        de.chmod(0o755)
        ads = self.dir / "bin" / "ads"
        if self.shape == "stays":
            ads.write_text('#!/bin/bash\nexec -a "$HPEESOF_DIR/bin/hpeesofde" sleep 900\n',
                           encoding="utf-8")
        else:
            ads.write_text('#!/bin/bash\n"$HPEESOF_DIR/bin/hpeesofde" &\nexit 0\n',
                           encoding="utf-8")
        ads.chmod(0o755)
        return self

    def __fspath__(self):
        # Without these two, `--ads str(ads)` silently passes the object's repr and no ADS root
        # exists at all — a test that "passes" by starting nothing.
        return str(self.dir)

    def __str__(self):
        return str(self.dir)

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)
        return False


class HeadlessHarness:
    """Shared fixture for every ads_headless.sh test class.

    A plain mixin (not a TestCase) so sibling classes get the sandbox homes, the shim cleanup
    and the Xvfb sweep without re-running each other's tests.
    """

    # Displays used by this run, so tearDown can sweep exactly what we created. These used to be
    # fixed numbers (`:96`/`:97`/`:98`), which made the suite go red the moment an operator started
    # their own ADS session on one of them — a test failing because someone else's screen was busy
    # is a false red, and worse, `require_display_free` then refused to run the real assertion.
    _ALLOC_FLOOR = 130
    _ALLOC_CEIL = 199
    _taken: set[int] = set()

    def setUp(self):
        self.displays: list[str] = []
        self.homes: list[str] = []
        self.extra_procs: list[subprocess.Popen] = []
        self.assertTrue(SCRIPT.is_file(), f"{SCRIPT} missing")

    def tearDown(self):
        for h in self.homes:
            # Leave no shim behind, whatever the assertions did.
            run(["stop", "--home", h], timeout=60)
            shutil.rmtree(h, ignore_errors=True)
        for pr in self.extra_procs:
            pr.kill()
            try:
                pr.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        # Last resort for a test that asserted its way past `stop`: reap the screens WE created
        # (pid file present) and drop the per-display bookkeeping. An X server this repo never
        # recorded is left alone, exactly as `stop` does.
        for disp in self.displays:
            n = disp.lstrip(":")
            pidfile = ROOT / "work" / f"xvfb-{n}.pid"
            if pidfile.is_file():
                try:
                    os.kill(int(pidfile.read_text().strip()), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass
            for suffix in ("pid", "created", "users", "log"):
                (ROOT / "work" / f"xvfb-{n}.{suffix}").unlink(missing_ok=True)

    def new_home(self) -> str:
        h = tempfile.mkdtemp(prefix="ads-hl-home-")
        self.homes.append(h)
        return h

    def drop_display_markers(self, disp: str, *suffixes: str) -> None:
        """Delete per-display Xvfb bookkeeping **only for a display this test allocated**.

        The rule exists because of a real accident: a fixture unconditionally unlinked
        `work/xvfb-96.*` for a display a *live operator instance* was using, and that instance's
        X server became unkillable by `stop` (its ownership evidence was gone). A test may destroy
        its own state; it may not destroy somebody else's.
        """
        assert disp in self.displays, (
            f"refusing to delete markers for {disp}: this test allocated {self.displays}"
        )
        n = disp.lstrip(":")
        for suffix in suffixes or ("pid", "created", "users", "log"):
            (ROOT / "work" / f"xvfb-{n}.{suffix}").unlink(missing_ok=True)

    def fresh_display(self) -> str:
        """Take a display number nobody is using.

        A number is only reusable within one process, so the class-level set keeps two tests in the
        same run from sharing a screen; the socket probe keeps us off the operator's screens.
        """
        for n in range(self._ALLOC_FLOOR, self._ALLOC_CEIL):
            if n in self._taken or pathlib.Path(f"/tmp/.X11-unix/X{n}").exists():
                continue
            self._taken.add(n)
            self.displays.append(f":{n}")
            return f":{n}"
        self.skipTest(f"no free display in {self._ALLOC_FLOOR}-{self._ALLOC_CEIL}; "
                      "refusing to share or kill someone else's X server")

    def status_text(self, home: str, display: str | None = None) -> str:
        display = display or (self.displays[0] if self.displays else d)
        return run(["status", "--home", home, "-d", display]).stdout

    def de_pids(self, home: str) -> list[str]:
        for line in self.status_text(home).splitlines():
            if line.startswith("de pids"):
                val = line.split(":", 1)[1].strip()
                return [] if val == "none-in-this-instance" else val.split()
        self.fail("status printed no 'de pids' line")

class InstanceIsolationTest(HeadlessHarness, unittest.TestCase):
    """ads_headless.sh: one instance per sandbox HOME, and stop kills exactly that one."""

    def test_two_instances_on_one_display_do_not_share_state_files(self):
        d = self.fresh_display()
        with FakeAds() as ads:
            a, b = self.new_home(), self.new_home()
            ra = run(["start", "--home", a, "--ads", str(ads), "-d", d])
            rb = run(["start", "--home", b, "--ads", str(ads), "-d", d])
            self.assertEqual(ra.returncode, 0, ra.stdout + ra.stderr)
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            time.sleep(2)

            sa, sb = self.status_text(a), self.status_text(b)
            ia = [l for l in sa.splitlines() if l.startswith("instance")][0].split(":")[1].strip()
            ib = [l for l in sb.splitlines() if l.startswith("instance")][0].split(":")[1].strip()
            self.assertNotEqual(ia, ib,
                                "two homes on the same display must be different instances; "
                                "display-keyed state files made them collide")

            # Each instance must see exactly its own shim, and not the sibling's.
            pa, pb = self.de_pids(a), self.de_pids(b)
            self.assertTrue(pa, "instance A must discover its own DE pids")
            self.assertTrue(pb, "instance B must discover its own DE pids")
            self.assertFalse(set(pa) & set(pb),
                             f"instances reported overlapping DE pids: {pa} vs {pb}")

    def test_stop_reaps_only_the_named_instance(self):
        d = self.fresh_display()
        with FakeAds() as ads:
            a, b = self.new_home(), self.new_home()
            run(["start", "--home", a, "--ads", str(ads), "-d", d])
            run(["start", "--home", b, "--ads", str(ads), "-d", d])
            time.sleep(2)
            pa, pb = self.de_pids(a), self.de_pids(b)
            self.assertTrue(pa and pb)

            rs = run(["stop", "--home", b])
            self.assertEqual(rs.returncode, 0, rs.stdout + rs.stderr)
            time.sleep(1)

            for pid in pb:
                self.assertFalse(pathlib.Path(f"/proc/{pid}").exists(),
                                 f"stopped instance left pid {pid} alive — the old code killed "
                                 "a launcher pid that had already exited")
            for pid in pa:
                self.assertTrue(pathlib.Path(f"/proc/{pid}").exists(),
                                f"stopping B killed A's pid {pid}: stop must not reach across "
                                "instances")

    def test_stop_refuses_to_guess_by_process_name(self):
        home = self.new_home()
        rs = run(["stop", "--home", home])
        self.assertEqual(rs.returncode, 0, rs.stdout + rs.stderr)
        self.assertIn("nothing recorded", (rs.stdout + rs.stderr).lower())
        self.assertIn("refusing", (rs.stdout + rs.stderr).lower())

    def test_stop_reaps_the_re_execed_shape_where_the_launcher_pid_is_already_gone(self):
        d = self.fresh_display()
        # Real ADS re-execs: the launcher pid recorded by `start` usually exits within moments,
        # so the old `stop` killed a dead pid and left the DE running. The surviving
        # process must still be found and reaped, by group, via this instance's HOME.
        with FakeAds("reexec") as ads:
            home = self.new_home()
            r = run(["start", "--home", home, "--ads", str(ads), "-d", d])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            time.sleep(3)
            pids = self.de_pids(home)
            self.assertTrue(pids, "the surviving DE process must be discovered for this instance")
            self.assertEqual(run(["stop", "--home", home]).returncode, 0)
            time.sleep(1)
            left = [p for p in pids if pathlib.Path(f"/proc/{p}").exists()]
            self.assertFalse(left, f"stop left {left} alive")

    def test_stop_never_kills_a_home_sharing_bystander(self):
        d = self.fresh_display()
        # Measured on this machine: the user's own GUI ADS session carries
        # HOME=/tmp/ads-mcp-scratch-home-2027, the same sandbox HOME as a scratch instance,
        # because ADS hands its launcher's HOME down the tree. Any discovery rule based on HOME
        # would therefore let `stop` reap the user's session. Only the group we
        # created at start may be killed.
        with FakeAds("stays") as ads:
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            mine = self.de_pids(home)
            self.assertTrue(mine)

            bystander = subprocess.Popen(["sleep", "900"], env={**os.environ, "HOME": home},
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
            try:
                # The bystander really does present the same HOME, i.e. the trap is live.
                for _ in range(20):   # /proc/<pid>/environ can read empty for a moment at exec
                    with open(f"/proc/{bystander.pid}/environ", "rb") as eh:
                        env = eh.read().split(b"\0")
                    if env != [b""]:
                        break
                    time.sleep(0.2)
                self.assertIn(b"HOME=" + home.encode(), env,
                              "the bystander must really share the sandbox HOME, or the test "
                              "proves nothing")

                self.assertEqual(run(["stop", "--home", home]).returncode, 0)
                time.sleep(1)
                self.assertFalse(any(pathlib.Path(f"/proc/{p}").exists() for p in mine),
                                 "our instance should be gone")
                self.assertTrue(pathlib.Path(f"/proc/{bystander.pid}").exists(),
                                "stop killed a process that merely shares this sandbox HOME — "
                                "that is how a user's GUI session gets reaped")
            finally:
                bystander.kill()
                bystander.wait(timeout=30)

    def test_status_reports_home_match_as_a_labelled_diagnostic(self):
        d = self.fresh_display()
        with FakeAds("stays") as ads:
            home = self.new_home()
            run(["start", "--home", home, "--ads", str(ads), "-d", d])
            time.sleep(2)
            out = self.status_text(home)
            self.assertIn("HOME match", out)
            self.assertIn("NOT used to decide what to kill", out)

    def test_start_still_requires_an_explicit_sandbox_home(self):
        # An explicit --home scopes license configuration to the test directory.
        env = dict(os.environ)
        r = subprocess.run(["bash", str(SCRIPT), "start", "--ads", "/nonexistent-ads-root"],
                           capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("refusing to start", r.stderr)

    def write_record(self, home: str, pid: int, name: str = "session.json") -> pathlib.Path:
        """A registry entry shaped like the provider's, written by hand (no ADS involved)."""
        d = pathlib.Path(home) / "hpeesof" / "de" / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        f = d / name
        f.write_text(json.dumps({"schema_version": 1, "id": str(pid), "host": "localhost",
                                 "exposed": "rpyc", "workspace_path": "", "workspace_name": "",
                                 "rpyc_port": 18000 + int(pid) % 1000, "version": "2026",
                                 "pid": int(pid)}), encoding="utf-8")
        return f

    def test_wait_accepts_the_documented_positional_timeout(self):
        d = self.fresh_display()
        # The usage block has always advertised `wait [--home DIR] [timeout_s]`; the old parser
        # rejected the bare number with `unknown arg`. A real instance backs it now, so
        # the timeout is the *wait loop's* timeout and not a missing-state early exit.
        with FakeAds("stays") as ads:
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            r = run(["wait", "--home", home, "5"], timeout=60)
        self.assertNotIn("unknown arg", r.stdout + r.stderr)
        self.assertIn("timeout after 5s", r.stdout + r.stderr)
        self.assertNotIn("registry ready", r.stdout + r.stderr)

    def test_wait_does_not_call_a_foreign_session_record_ready(self):
        d = self.fresh_display()
        # Negative control for the readiness rule. A live process that merely *looks* like a
        # registered DE (a session record naming its pid) must not make `wait` report ready for
        # an instance that never produced a record: with a shared sandbox HOME that is exactly
        # how `wait` used to green-light a sibling instance's — or the operator's own GUI's —
        # session.
        with FakeAds("stays") as ads:
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            stranger = subprocess.Popen(["sleep", "900"], start_new_session=True,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.extra_procs.append(stranger)
            time.sleep(0.2)
            self.write_record(home, stranger.pid)
            r = run(["wait", "--home", home, "5"], timeout=90)
            self.assertNotIn("registry ready", r.stdout + r.stderr)
            self.assertIn("timeout after 5s", r.stdout + r.stderr)
            self.assertIn("belong to someone", r.stdout + r.stderr)

            # Positive control: our own pid's record makes it ready immediately.
            mine = self.de_pids(home)
            self.assertTrue(mine, "the instance must have a discoverable DE pid")
            mine_pid = int(mine[0])
            self.write_record(home, mine_pid, name="mine.json")
            r2 = run(["wait", "--home", home, "30"], timeout=90)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn("registry ready", r2.stdout + r2.stderr)
            # `wait` cats the records it accepted: exactly ours, never the stranger's.
            self.assertIn(f'"pid": {mine_pid}', r2.stdout)
            self.assertNotIn(f'"pid": {stranger.pid}', r2.stdout)

    def test_status_separates_my_records_from_everyone_elses(self):
        d = self.fresh_display()
        with FakeAds("stays") as ads:
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            stranger = subprocess.Popen(["sleep", "900"], start_new_session=True,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.extra_procs.append(stranger)
            self.write_record(home, stranger.pid, name="foreign.json")
            out = self.status_text(home)
            self.assertIn("of them MINE", out)
            self.assertIn("0 of them MINE", out)
            self.assertIn("different instance or to a GUI you started yourself", out)

    def test_start_refuses_to_launch_into_a_live_process_group(self):
        d = self.fresh_display()
        # `start` guarded itself with `kill -0 $(cat $ADS_PID)` — the LAUNCHER pid, which ADS
        # re-execs away. Two `start`s therefore both succeeded and the second overwrote
        # work/ads-<iid>.pgid, so the first instance's process group was forgotten and could
        # never be stopped again. The guard is the group now.
        with FakeAds("reexec") as ads:
            home = self.new_home()
            r1 = run(["start", "--home", home, "--ads", str(ads), "-d", d])
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            time.sleep(3)
            pgid_file = ROOT / "work" / f"ads-{self.iid_of(home)}.pgid"
            self.assertTrue(pgid_file.is_file(), r1.stdout + r1.stderr)
            before = pgid_file.read_text().strip()
            mine = self.de_pids(home)
            self.assertTrue(mine, "the first instance must be running and discoverable")

            r2 = run(["start", "--home", home, "--ads", str(ads), "-d", d])
            self.assertNotEqual(r2.returncode, 0,
                                "a second start into a still-live process group must be refused")
            self.assertIn("already running", (r2.stdout + r2.stderr).lower())
            self.assertEqual(pgid_file.read_text().strip(), before,
                             "the refused start overwrote the process-group record")
            self.assertEqual(self.de_pids(home), mine, "the refused start disturbed the instance")
            # ...and the instance it refused to clobber is still stoppable.
            self.assertEqual(run(["stop", "--home", home]).returncode, 0)
            time.sleep(1)
            self.assertFalse([x for x in mine if pathlib.Path(f"/proc/{x}").exists()])

    def iid_of(self, home: str) -> str:
        for line in self.status_text(home).splitlines():
            if line.startswith("instance"):
                return line.split(":", 1)[1].strip()
        self.fail("status printed no 'instance' line")


class XvfbLifecycleTest(HeadlessHarness, unittest.TestCase):
    """Xvfb is a per-display shared resource: it must outlive the first instance off the
    display and die with the last, and it must only ever be killed by a pid we own."""

    def xvfb_paths(self, disp: str):
        n = disp.lstrip(":")
        w = ROOT / "work"
        return (w / f"xvfb-{n}.pid", w / f"xvfb-{n}.created", w / f"xvfb-{n}.users")

    def display_up(self, disp: str) -> bool:
        return subprocess.run(["xdpyinfo", "-display", disp], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0

    def waiting_xvfb_pid(self, disp: str) -> int | None:
        pidf, _created, _users = self.xvfb_paths(disp)
        if not pidf.is_file():
            return None
        try:
            pid = int(pidf.read_text().strip())
        except ValueError:
            return None
        return pid if pathlib.Path(f"/proc/{pid}").is_dir() else None

    def require_display_free(self, disp: str) -> None:
        """A screen left by a crashed run of THIS test still has our ownership marker."""
        pidf, created, _users = self.xvfb_paths(disp)
        n = disp.lstrip(":")
        own = [ROOT / "work" / f"xvfb-{n}.{s}" for s in ("pid", "created", "users", "log")]
        if not self.display_up(disp):
            for f in own:
                f.unlink(missing_ok=True)
            return
        if pidf.is_file():
            try:
                os.kill(int(pidf.read_text().strip()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass
            time.sleep(1)
        for f in own:
            f.unlink(missing_ok=True)
        self.assertFalse(self.display_up(disp),
                         f"an Xvfb is already serving {disp} and this repo did not start it; "
                         "the Xvfb lifecycle tests need that display to themselves")

    def test_xvfb_outlives_the_first_instance_and_dies_with_the_last(self):
        d = self.fresh_display()
        # `do_stop` used to never touch Xvfb at all: six screens were alive on this machine, one
        # of them (`Xvfb :95`) without even a pid file. It is a per-display shared resource, so
        # the rule is last-one-out — not first-one-out, and never a process-name scan.
        with FakeAds("stays") as ads:
            self.require_display_free(d)
            a, b = self.new_home(), self.new_home()
            self.assertEqual(run(["start", "--home", a, "--ads", str(ads), "-d", d]).returncode, 0)
            self.assertEqual(run(["start", "--home", b, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)

            pid = self.waiting_xvfb_pid(d)
            self.assertIsNotNone(pid, "the first start must record the Xvfb pid it created")
            self.assertTrue(self.display_up(d))
            _pidf, created, users = self.xvfb_paths(d)
            self.assertTrue(created.is_file(), "creating the Xvfb must be recorded as ownership")
            self.assertEqual(len(users.read_text().split()), 2,
                             "both instances must be booked on the display")

            r = run(["stop", "--home", a])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("left running", r.stdout + r.stderr)
            time.sleep(1)
            self.assertIsNotNone(self.waiting_xvfb_pid(d),
                                 "stopping one of two instances killed the screen the other is on")
            self.assertTrue(self.display_up(d))

            r = run(["stop", "--home", b])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("reclaimed Xvfb", r.stdout + r.stderr)
            time.sleep(1)
            self.assertIsNone(self.waiting_xvfb_pid(d),
                              "the last instance off the display left its Xvfb running")
            self.assertFalse(self.display_up(d))
            for f in self.xvfb_paths(d):
                self.assertFalse(f.exists(), f"{f} survived the reclamation")

    def test_stop_still_reclaims_our_xvfb_after_the_shared_markers_vanish(self):
        """Ownership must survive somebody deleting the shared per-display files.

        Real incident behind this test: a fixture removed `work/xvfb-96.{pid,created,log}` while a
        live instance owned that screen; `stop` then printed "Xvfb :96 was not started by this
        repo" and left running an X server this repo had itself started — and had announced as
        "owned by instance …" at start time. The per-instance claim is the evidence that cannot be
        removed by whoever cleans up after a different display.
        """
        with FakeAds("stays") as ads:
            d = self.fresh_display()
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            pid = self.waiting_xvfb_pid(d)
            self.assertIsNotNone(pid, "the Xvfb we started never appeared")
            self.drop_display_markers(d, "pid", "created", "log")

            r = run(["stop", "--home", home])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("per-instance ownership record", r.stdout + r.stderr,
                          "the recovery path must say which evidence it used")
            time.sleep(1)
            self.assertFalse(self.display_up(d),
                             "an X server we started survived because its evidence was deleted")

    def test_stop_reclaims_xvfb_when_the_pid_file_is_lost(self):
        d = self.fresh_display()
        # The `Xvfb :95` case: a lost pid file must not turn our own screen into an orphan. The
        # fallback is an exact `ps` argv match for `Xvfb <display>` under our uid, gated on the
        # ownership marker — never a name-pattern kill.
        with FakeAds("stays") as ads:
            self.require_display_free(d)
            home = self.new_home()
            self.assertEqual(run(["start", "--home", home, "--ads", str(ads), "-d", d]).returncode, 0)
            time.sleep(2)
            pid = self.waiting_xvfb_pid(d)
            self.assertIsNotNone(pid)
            self.drop_display_markers(d, "pid")

            r = run(["stop", "--home", home])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("recovered Xvfb pid", r.stdout + r.stderr)
            time.sleep(1)
            self.assertFalse(pathlib.Path(f"/proc/{pid}").exists(),
                             f"Xvfb {pid} survived with its pid file gone")
            self.assertFalse(self.display_up(d))

    def test_stop_leaves_an_xserver_this_repo_did_not_create(self):
        d = self.fresh_display()
        # Ownership, not availability: an X server that was already serving the display when we
        # arrived is someone else's, and `stop` must say so instead of reaping it.
        with FakeAds("stays") as ads:
            self.drop_display_markers(d, "pid", "created", "users", "log")
            self.assertFalse(self.display_up(d), ":96 must be free for this test")
            foreign = subprocess.Popen(["Xvfb", d, "-screen", "0", "1600x1200x24"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
            self.extra_procs.append(foreign)
            for _ in range(20):
                if self.display_up(d):
                    break
                time.sleep(0.5)
            self.assertTrue(self.display_up(d), "the foreign Xvfb never came up")

            home = self.new_home()
            r = run(["start", "--home", home, "--ads", str(ads), "-d", d])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("not started by this instance", r.stdout)
            _pidf, created, _users = self.xvfb_paths(d)
            self.assertFalse(created.is_file(), "we must not claim an X server we did not make")

            r = run(["stop", "--home", home])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("was not started by this repo", r.stdout + r.stderr)
            time.sleep(1)
            self.assertTrue(pathlib.Path(f"/proc/{foreign.pid}").exists(),
                            "stop killed an X server it did not create")


class VerifySessionSelectionTest(unittest.TestCase):
    """The red line: the gate must never drive "whichever record sorts first".

    tools/verify_session.py used to do `rec = recs[0]` — filename order over
    <home>/hpeesof/de/sessions — and treated --expect-pid as one more check that did not abort.
    With the operator's own GUI record and a sandbox record under one HOME, the gate connected
    to the USER's ADS and ran de.open_workspace(force=True) plus a cancellable long job there.
    """

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "verify_session_under_test", str(ROOT / "tools" / "verify_session.py"))
        cls.vs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.vs)

    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="vs-sel-home-"))
        self.sess = self.home / "hpeesof" / "de" / "sessions"
        self.sess.mkdir(parents=True)
        self.marker = pathlib.Path(tempfile.mkdtemp(prefix="vs-driven-")) / "DRIVEN"
        self.server = pathlib.Path(self.marker.parent) / "fake-server.sh"
        # A front-end that only records that it was launched: if the gate ever reaches for a
        # session it should have refused, this file exists and the test fails loudly.
        self.server.write_text("\n".join(["#!/bin/bash",
                                            f"touch {self.marker}",
                                            "sleep 30", ""]), encoding="utf-8")
        self.server.chmod(0o755)
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for pr in self.procs:
            pr.kill()
            try:
                pr.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.marker.parent, ignore_errors=True)

    def live_pid(self, tag: str) -> int:
        pr = subprocess.Popen(["sleep", "900"], start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(pr)
        return pr.pid

    def record(self, name: str, pid: int) -> None:
        (self.sess / name).write_text(json.dumps(
            {"schema_version": 1, "id": str(pid), "host": "localhost", "exposed": "rpyc",
             "workspace_path": "", "workspace_name": "", "rpyc_port": 18000 + pid % 1000,
             "version": "2026", "pid": pid}), encoding="utf-8")

    def run_gate(self, extra: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(ROOT / "tools" / "verify_session.py"),
                               "--home", str(self.home), "--server", str(self.server),
                               "--ads", "/nonexistent-ads-root", *extra],
                              capture_output=True, text=True, timeout=120)

    # ---- unit level ------------------------------------------------------------------
    def test_two_records_without_expect_pid_refuse_to_run(self):
        foreign, mine = self.live_pid("foreign"), self.live_pid("mine")
        self.record("aaaa-user-gui.json", foreign)   # sorts FIRST on purpose
        self.record("zzzz-sandbox.json", mine)
        recs = self.vs.read_records(self.home)
        self.assertEqual(len(recs), 2)
        rec, why = self.vs.select_record(recs, None)
        self.assertIsNone(rec, "the gate picked one of two records without being told which")
        self.assertIn("refusing to guess", why)
        self.assertIn(str(foreign), why)             # candidates must be listed for a human
        self.assertIn(str(mine), why)

    def test_expect_pid_selects_by_pid_not_by_filename(self):
        foreign, mine = self.live_pid("foreign"), self.live_pid("mine")
        self.record("aaaa-user-gui.json", foreign)   # the user's GUI sorts first
        self.record("zzzz-sandbox.json", mine)
        recs = self.vs.read_records(self.home)
        self.assertEqual(self.vs._pid_of(recs[0]), foreign, "precondition: recs[0] is the GUI one")
        rec, why = self.vs.select_record(recs, mine)
        self.assertIsNotNone(rec, why)
        self.assertEqual(self.vs._pid_of(rec), mine,
                         "--expect-pid still handed back the other session")

    def test_expect_pid_matching_nothing_selects_nothing(self):
        foreign = self.live_pid("foreign")
        self.record("aaaa-user-gui.json", foreign)
        recs = self.vs.read_records(self.home)
        rec, why = self.vs.select_record(recs, self.live_pid("ghost"))
        self.assertIsNone(rec, "a --expect-pid that matches nothing fell back to another session")
        self.assertIn("refusing to drive", why)

    # ---- end to end: nothing must be launched at all ---------------------------------
    def test_gate_never_launches_a_front_end_for_an_ambiguous_registry(self):
        foreign, mine = self.live_pid("foreign"), self.live_pid("mine")
        self.record("aaaa-user-gui.json", foreign)
        self.record("zzzz-sandbox.json", mine)
        r = self.run_gate([])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("refusing to guess", r.stdout + r.stderr)
        self.assertFalse(self.marker.exists(),
                         "verify_session.py drove a front-end against an ambiguous registry")

    def test_gate_aborts_instead_of_driving_the_wrong_session_when_expect_pid_is_stale(self):
        # The exact shape of the incident: a stale --expect-pid (the session died, or was never
        # this one) and the operator's GUI record sitting in the registry. Old behaviour: pick
        # recs[0] = the GUI, drive it, report the pid mismatch as one failed check at the end.
        foreign = self.live_pid("foreign")
        self.record("aaaa-user-gui.json", foreign)
        r = self.run_gate(["--expect-pid", str(self.live_pid("ghost")), "--open-workspace",
                           "/tmp/should_never_be_opened_wrk"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("refusing to drive", r.stdout + r.stderr)
        self.assertFalse(self.marker.exists(),
                         "with a stale --expect-pid the gate still started the server and would "
                         "have run de.open_workspace(force=True) in someone else's ADS")

    def test_single_record_is_still_accepted_without_expect_pid(self):
        # The documented convenience path must not regress into "always refuse".
        mine = self.live_pid("mine")
        self.record("only.json", mine)
        recs = self.vs.read_records(self.home)
        rec, why = self.vs.select_record(recs, None)
        self.assertIsNotNone(rec, why)
        self.assertEqual(self.vs._pid_of(rec), mine)


if __name__ == "__main__":
    unittest.main()
