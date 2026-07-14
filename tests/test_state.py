"""Adversarial run-state contract: path-safe ids, atomic reservation, and
manifests bound to the reserved run identity (owned FD, no path re-traversal)."""

import errno
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import state as state_mod
from fable_session.state import (
    RunCollisionError,
    StateCommitUncertain,
    StateError,
    open_dry_run,
    reserve_run,
    runs_dir,
)


class StateFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state_dir = self.base / "state"
        self.outside = self.base / "outside"
        self.outside.mkdir()

    def tree(self):
        return sorted(str(p.relative_to(self.base)) for p in self.base.rglob("*"))

    def reserve(self, run_id):
        res = reserve_run(run_id, state_dir=self.state_dir)
        self.addCleanup(res.close)
        return res

    def dry(self, run_id):
        res = open_dry_run(run_id, state_dir=self.state_dir)
        self.addCleanup(res.close)
        return res


class TestRunIdValidation(StateFixture):
    BAD_RUN_IDS = (
        "",
        ".",
        "..",
        "../pwn",
        "../../../../tmp/pwn",
        "a/b",
        "/etc/passwd",
        "a\\b",
        "a b",
        "a\tb",
        "a\nb",
        "a\x00b",
        "a\x1bb",
        ".hidden",
        "-dash-first",
        "run.id",
        "x" * 129,
        # Python's '$' anchor matches before one final newline; fullmatch
        # must reject a single trailing newline and any other trailing
        # whitespace/control character.
        "run-a\n",
        "run-a\r",
        "run-a\t",
        "run-a ",
        "run-a\x0b",
        "run-a\x00",
        " run-a",
    )

    def test_bad_run_ids_rejected_by_reserve_and_dry_run(self):
        for bad in self.BAD_RUN_IDS:
            with self.assertRaises(StateError, msg=f"reserve accepted {bad!r}"):
                reserve_run(bad, state_dir=self.state_dir)
            with self.assertRaises(StateError, msg=f"dry-run accepted {bad!r}"):
                open_dry_run(bad, state_dir=self.state_dir)

    def test_traversal_creates_nothing_anywhere(self):
        before = self.tree()
        for bad in ("../pwn", "../../evil", "/abs/pwn", "..", "a/../../b"):
            with self.assertRaises(StateError):
                reserve_run(bad, state_dir=self.state_dir)
            with self.assertRaises(StateError):
                open_dry_run(bad, state_dir=self.state_dir)
        # Nothing was created inside OR outside the state root.
        self.assertEqual(self.tree(), before)

    def test_open_dry_run_rejects_launch_namespace_ids(self):
        # Open-or-create is dry-run-only: a valid launch-style id must be
        # refused BEFORE any state directory is created, so launch collision
        # semantics can never be bypassed through the dry-run path.
        for launch_id in ("run-a", "20260710T120000Z-example-abc123def456"):
            with self.assertRaisesRegex(StateError, "dry-run",
                                        msg=f"accepted {launch_id!r}"):
                open_dry_run(launch_id, state_dir=self.state_dir)
        self.assertEqual(self.tree(), [str(self.outside.relative_to(self.base))])


class TestReservation(StateFixture):
    def test_reserve_creates_dir_under_canonical_runs(self):
        res = self.reserve("20260710T120000Z-example-abc123def456")
        self.assertTrue(res.path.is_dir())
        self.assertEqual(res.path.parent, runs_dir(self.state_dir))
        self.assertTrue(
            res.path.resolve().is_relative_to(runs_dir(self.state_dir).resolve())
        )

    def test_reserving_same_id_twice_is_a_collision(self):
        self.reserve("run-a")
        with self.assertRaises(RunCollisionError):
            reserve_run("run-a", state_dir=self.state_dir)

    def test_collision_never_touches_existing_manifest(self):
        res = self.reserve("run-a")
        path = res.write_manifest({"owner": "first"})
        with self.assertRaises(RunCollisionError):
            reserve_run("run-a", state_dir=self.state_dir)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["owner"], "first")

    def test_filesystem_failure_becomes_state_error(self):
        # The state dir path is a *file*: every mkdir under it must fail with
        # a handled StateError, never a raw OSError.
        self.state_dir.write_text("blocked", encoding="utf-8")
        with self.assertRaises(StateError):
            reserve_run("run-a", state_dir=self.state_dir)
        with self.assertRaises(StateError):
            open_dry_run("dryrun-a", state_dir=self.state_dir)


class TestManifestWrites(StateFixture):
    def test_manifest_update_is_atomic_and_leaves_no_temp_file(self):
        res = self.reserve("run-a")
        path = res.write_manifest({"status": "pending"})
        res.write_manifest({"status": "launched"})
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["status"], "launched"
        )
        self.assertEqual([p.name for p in path.parent.iterdir()], ["manifest.json"])

    def test_symlinked_run_dir_cannot_escape_state_root(self):
        runs = runs_dir(self.state_dir)
        runs.mkdir(parents=True)
        (runs / "dryrun-evil").symlink_to(self.outside)
        (runs / "evil").symlink_to(self.outside)
        with self.assertRaises(StateError):
            open_dry_run("dryrun-evil", state_dir=self.state_dir)
        # A planted entry of ANY kind is a reservation collision, never
        # opened or followed.
        with self.assertRaises(RunCollisionError):
            reserve_run("evil", state_dir=self.state_dir)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertTrue((runs / "dryrun-evil").is_symlink())
        self.assertTrue((runs / "evil").is_symlink())

    def test_symlinked_run_dir_cannot_hijack_sibling_run(self):
        res = self.reserve("victim")
        victim = res.write_manifest({"owner": "victim"})
        (runs_dir(self.state_dir) / "dryrun-evil").symlink_to(
            runs_dir(self.state_dir) / "victim"
        )
        with self.assertRaises(StateError):
            open_dry_run("dryrun-evil", state_dir=self.state_dir)
        self.assertEqual(
            json.loads(victim.read_text(encoding="utf-8"))["owner"], "victim"
        )


class TestRunsRootContainment(StateFixture):
    """The runs root must be the LITERAL child of the canonical state root.

    A persisted ``<state>/runs -> outside`` symlink used to be silently
    dereferenced by resolve(), making ``outside`` the write base. It must be
    rejected outright, and a path swapped after the trusted directory FD is
    opened must not be able to redirect any write."""

    def test_symlinked_runs_root_rejected_nothing_created_outside(self):
        self.state_dir.mkdir()
        (self.state_dir / "runs").symlink_to(self.outside)
        with self.assertRaisesRegex(StateError, "symlinked runs roots"):
            reserve_run("run-a", state_dir=self.state_dir)
        # The dry-run flow creates directories implicitly; it must refuse too.
        with self.assertRaisesRegex(StateError, "symlinked runs roots"):
            open_dry_run("dryrun-example-abc123", state_dir=self.state_dir)
        self.assertEqual(list(self.outside.iterdir()), [])
        # The symlink itself was left untouched, not replaced or followed.
        self.assertTrue((self.state_dir / "runs").is_symlink())

    def test_runs_root_swap_after_open_cannot_redirect_write(self):
        # Replacement race: the attacker swaps <state>/runs for an outside
        # symlink right AFTER the trusted FD is opened. The reservation and
        # every write must follow the FD (the real directory, wherever it
        # moved), never the new path.
        self.reserve("keep")
        runs = runs_dir(self.state_dir)
        moved = self.base / "moved-runs"
        real_open_runs_root = state_mod._open_runs_root

        def swap_after_open(state_dir):
            fd = real_open_runs_root(state_dir)
            runs.rename(moved)
            runs.symlink_to(self.outside)
            return fd

        with mock.patch.object(state_mod, "_open_runs_root", swap_after_open):
            with reserve_run("run-b", state_dir=self.state_dir) as res:
                res.write_manifest({"owner": "trusted"})

        self.assertEqual(list(self.outside.iterdir()), [])
        written = json.loads(
            (moved / "run-b" / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written["owner"], "trusted")

    def test_run_dir_swap_after_reservation_cannot_redirect_write(self):
        # Same race one level down: the run directory path is swapped for an
        # outside symlink after the reservation holds its FD. The write
        # follows the held FD into the moved real directory.
        res = self.reserve("run-a")
        runs = runs_dir(self.state_dir)
        moved = self.base / "moved-run"
        (runs / "run-a").rename(moved)
        (runs / "run-a").symlink_to(self.outside)

        res.write_manifest({"owner": "trusted"})

        self.assertEqual(list(self.outside.iterdir()), [])
        written = json.loads((moved / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(written["owner"], "trusted")


class TestStateRootTrust(StateFixture):
    """V3 BLOCK 1: the state root itself must be trusted via directory FDs.

    The reviewed code resolved/created the state-root *path* and then opened
    it: a same-user replacement between resolve() and os.open(root) redirected
    every run/manifest write into an attacker-chosen directory (the repro
    created ``outside/runs/run-a``). The state root must be traversed and
    created component-by-component from a trusted anchor with
    ``O_DIRECTORY | O_NOFOLLOW``; symlink components — including the state
    root's final component — are rejected outright."""

    def test_persisted_symlinked_state_root_rejected(self):
        self.state_dir.symlink_to(self.outside)
        with self.assertRaisesRegex(StateError, "symlink"):
            reserve_run("run-a", state_dir=self.state_dir)
        with self.assertRaisesRegex(StateError, "symlink"):
            open_dry_run("dryrun-a", state_dir=self.state_dir)
        self.assertEqual(list(self.outside.iterdir()), [])
        # The symlink was left in place, never followed or replaced.
        self.assertTrue(self.state_dir.is_symlink())

    def test_symlinked_intermediate_component_rejected(self):
        real = self.base / "real"
        real.mkdir()
        link = self.base / "link"
        link.symlink_to(real)
        with self.assertRaisesRegex(StateError, "symlink"):
            reserve_run("run-a", state_dir=link / "state")
        with self.assertRaisesRegex(StateError, "symlink"):
            open_dry_run("dryrun-a", state_dir=link / "state")
        self.assertEqual(list(real.iterdir()), [])

    def test_root_swap_in_open_window_cannot_redirect_writes(self):
        # The exact reviewed window: the state root directory exists and is
        # swapped for an outside symlink right before the trusting open call.
        # Nothing may ever be created under ``outside``.
        self.state_dir.mkdir()
        moved = self.base / "moved-state"
        swapped = {"done": False}
        real_open = os.open

        def swapping_open(path, flags, *args, **kwargs):
            name = os.fspath(path)
            if not swapped["done"] and (
                name == str(self.state_dir)
                or (kwargs.get("dir_fd") is not None
                    and name == self.state_dir.name)
            ):
                swapped["done"] = True
                self.state_dir.rename(moved)
                self.state_dir.symlink_to(self.outside)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(state_mod.os, "open", swapping_open):
            with self.assertRaises(StateError):
                reserve_run("run-a", state_dir=self.state_dir)
        self.assertTrue(swapped["done"], "the race window was never exercised")
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [])

    def test_root_swap_in_mkdir_window_cannot_redirect_writes(self):
        # Same race one step earlier: the state root does not exist yet and
        # the freshly created final component is swapped for an outside
        # symlink before it is opened.
        swapped = {"done": False}
        real_mkdir = os.mkdir

        def swapping_mkdir(path, *args, **kwargs):
            real_mkdir(path, *args, **kwargs)
            name = os.path.basename(os.fspath(path)) or os.fspath(path)
            if not swapped["done"] and name == self.state_dir.name:
                swapped["done"] = True
                self.state_dir.rmdir()
                self.state_dir.symlink_to(self.outside)

        with mock.patch.object(state_mod.os, "mkdir", swapping_mkdir):
            with self.assertRaisesRegex(StateError, "symlink"):
                reserve_run("run-a", state_dir=self.state_dir)
        self.assertTrue(swapped["done"], "the race window was never exercised")
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_no_fd_leak_on_success_or_failure(self):
        def open_fds():
            return sorted(os.listdir("/proc/self/fd"))

        before = open_fds()
        with reserve_run("run-a", state_dir=self.state_dir) as res:
            res.write_manifest({"x": 1})
        self.assertEqual(open_fds(), before)

        (runs_dir(self.state_dir) / "dryrun-evil").symlink_to(self.outside)
        with self.assertRaises(StateError):
            open_dry_run("dryrun-evil", state_dir=self.state_dir)
        self.assertEqual(open_fds(), before)

        bad_state = self.base / "bad-state"
        bad_state.symlink_to(self.outside)
        with self.assertRaises(StateError):
            reserve_run("run-b", state_dir=bad_state)
        self.assertEqual(open_fds(), before)

        def failing_replace(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        with reserve_run("run-c", state_dir=self.state_dir) as res:
            with mock.patch.object(state_mod.os, "replace", failing_replace):
                with self.assertRaises(StateError):
                    res.write_manifest({"x": 2})
        self.assertEqual(open_fds(), before)


class TestManifestTempConcurrency(StateFixture):
    """V3 BLOCK 2: concurrent manifest writers must never share a temp entry.

    The reviewed code used one fixed ``manifest.json.tmp`` name and unlinked
    it before each write: writer B could unlink writer A's open temp and
    publish an inode A was still changing, so a reader could observe a
    partial or mutable-after-publish manifest. Every writer must use its own
    unpredictable ``O_CREAT | O_EXCL | O_NOFOLLOW`` temp, write fully, fsync,
    close, and only then atomically publish; failure cleans only its own
    temp. Concurrency happens in the deterministic dry-run namespace, the
    only place two writers may legitimately share a run directory."""

    def setUp(self):
        super().setUp()
        self.res = open_dry_run("dryrun-a", state_dir=self.state_dir)
        self.addCleanup(self.res.close)
        self.run_dir = runs_dir(self.state_dir) / "dryrun-a"
        self.manifest = self.run_dir / "manifest.json"

    def read_current(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def test_interleaved_writers_publish_only_complete_payloads(self):
        # Deterministic interleaving: while writer A has written its temp but
        # not yet published, writer B performs a complete write+publish. B's
        # publication must be a complete valid payload, A's temp must survive
        # B, and the final manifest is A's complete payload (last writer
        # wins).
        observed = []
        nested = {"active": False}
        real_replace = os.replace

        def interleaving_replace(src, dst, *args, **kwargs):
            if dst == "manifest.json" and not nested["active"]:
                nested["active"] = True
                with open_dry_run("dryrun-a", state_dir=self.state_dir) as other:
                    other.write_manifest({"owner": "B", "n": 2})
                observed.append(self.read_current())
            return real_replace(src, dst, *args, **kwargs)

        with mock.patch.object(state_mod.os, "replace", interleaving_replace):
            self.res.write_manifest({"owner": "A", "n": 1})

        self.assertEqual(observed, [{"owner": "B", "n": 2}])
        self.assertEqual(self.read_current(), {"owner": "A", "n": 1})
        self.assertEqual([p.name for p in self.run_dir.iterdir()],
                         ["manifest.json"])

    def test_temp_names_are_unique_per_write(self):
        names = []
        real_open = os.open

        def recording_open(path, flags, *args, **kwargs):
            name = os.fspath(path)
            if kwargs.get("dir_fd") is not None and name.endswith(".tmp"):
                names.append(name)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(state_mod.os, "open", recording_open):
            self.res.write_manifest({"n": 1})
            self.res.write_manifest({"n": 2})

        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1])
        self.assertNotIn("manifest.json.tmp", names)

    def test_preplanted_temp_symlink_never_receives_payload(self):
        target = self.outside / "target"
        target.write_text("untouched", encoding="utf-8")
        fixed = "f" * 32
        planted = self.run_dir / f".manifest-{fixed}.tmp"
        planted.symlink_to(target)
        with mock.patch.object(state_mod.secrets, "token_hex",
                               return_value=fixed):
            with self.assertRaisesRegex(StateError, "temp"):
                self.res.write_manifest({"owner": "evil"})
        self.assertEqual(target.read_text(encoding="utf-8"), "untouched")
        self.assertTrue(planted.is_symlink())
        self.assertFalse(self.manifest.exists())

    def test_publish_failure_cleans_only_its_own_temp(self):
        self.res.write_manifest({"owner": "first"})
        # Another writer's in-flight temp (e.g. from a crash) must survive.
        foreign = self.run_dir / (".manifest-" + "a" * 32 + ".tmp")
        foreign.write_text("foreign writer in flight", encoding="utf-8")

        def failing_replace(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        with mock.patch.object(state_mod.os, "replace", failing_replace):
            with self.assertRaisesRegex(StateError, "cannot write manifest"):
                self.res.write_manifest({"owner": "second"})

        self.assertEqual(self.read_current()["owner"], "first")
        self.assertEqual(sorted(p.name for p in self.run_dir.iterdir()),
                         sorted(["manifest.json", foreign.name]))
        self.assertEqual(foreign.read_text(encoding="utf-8"),
                         "foreign writer in flight")

    def test_payload_is_fsynced_before_publish(self):
        events = []
        real_fsync, real_replace = os.fsync, os.replace

        def recording_fsync(fd):
            events.append("fsync")
            return real_fsync(fd)

        def recording_replace(*args, **kwargs):
            events.append("replace")
            return real_replace(*args, **kwargs)

        with mock.patch.object(state_mod.os, "fsync", recording_fsync), \
                mock.patch.object(state_mod.os, "replace", recording_replace):
            self.res.write_manifest({"n": 1})

        self.assertIn("fsync", events)
        self.assertIn("replace", events)
        self.assertLess(events.index("fsync"), events.index("replace"))


class TestManifestWriteLoop(StateFixture):
    """V4 BLOCK 1: the temp write loop must make progress or fail — never spin.

    The reviewed loop was ``view = view[os.write(fd, view):]``: an os.write
    that returns 0 (or a pathological negative) sliced nothing off and spun
    forever, hanging any launcher or watchdog waiting on the writer. Zero
    progress must be a prompt handled StateError; ordinary partial writes
    must still complete the exact payload; EINTR retries must be bounded;
    other OSErrors must surface as StateError. Failure never publishes,
    removes only this writer's own temp, and leaves the previous complete
    manifest unchanged."""

    def setUp(self):
        super().setUp()
        self.res = reserve_run("run-a", state_dir=self.state_dir)
        self.addCleanup(self.res.close)
        self.run_dir = runs_dir(self.state_dir) / "run-a"
        self.manifest = self.run_dir / "manifest.json"

    def entries(self):
        return sorted(p.name for p in self.run_dir.iterdir())

    def test_partial_writes_complete_the_exact_payload(self):
        payload = {"status": "launched", "blob": "x" * 200}
        expected = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        real_write = os.write
        counts = []

        def short_write(fd, view):
            n = real_write(fd, bytes(memoryview(view)[:7]))
            counts.append(n)
            return n

        with mock.patch.object(state_mod.os, "write", short_write):
            path = self.res.write_manifest(payload)

        self.assertGreater(len(counts), 2, "short-write path was never exercised")
        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(self.entries(), ["manifest.json"])

    def test_zero_progress_write_raises_promptly_without_hanging(self):
        self.res.write_manifest({"owner": "first"})
        foreign = self.run_dir / (".manifest-" + "b" * 32 + ".tmp")
        foreign.write_text("foreign writer in flight", encoding="utf-8")
        before_fds = sorted(os.listdir("/proc/self/fd"))

        start = time.monotonic()
        with mock.patch.object(state_mod.os, "write", return_value=0):
            with self.assertRaisesRegex(StateError, "no progress"):
                self.res.write_manifest({"owner": "second"})
        self.assertLess(time.monotonic() - start, 1.0,
                        "zero-progress write did not fail promptly")

        # Previous complete manifest unchanged; own temp removed; another
        # writer's foreign temp survives; no FD leaked.
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")),
                         {"owner": "first"})
        self.assertEqual(self.entries(),
                         sorted(["manifest.json", foreign.name]))
        self.assertEqual(foreign.read_text(encoding="utf-8"),
                         "foreign writer in flight")
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_negative_write_return_is_also_rejected(self):
        with mock.patch.object(state_mod.os, "write", return_value=-1):
            with self.assertRaisesRegex(StateError, "no progress"):
                self.res.write_manifest({"owner": "x"})
        self.assertEqual(self.entries(), [])

    def test_interrupted_writes_are_retried_to_completion(self):
        payload = {"status": "pending", "blob": "y" * 100}
        expected = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        real_write = os.write
        calls = {"n": 0}

        def flaky_write(fd, view):
            calls["n"] += 1
            # Every other call is interrupted; progress happens in between.
            if calls["n"] % 2 == 1:
                raise InterruptedError(4, "Interrupted system call")
            return real_write(fd, bytes(memoryview(view)[:11]))

        with mock.patch.object(state_mod.os, "write", flaky_write):
            path = self.res.write_manifest(payload)

        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(self.entries(), ["manifest.json"])

    def test_endless_interrupts_hit_the_bound_and_fail_handled(self):
        self.res.write_manifest({"owner": "first"})

        def always_interrupted(fd, view):
            raise InterruptedError(4, "Interrupted system call")

        start = time.monotonic()
        with mock.patch.object(state_mod.os, "write", always_interrupted):
            with self.assertRaisesRegex(StateError, "interrupted"):
                self.res.write_manifest({"owner": "second"})
        self.assertLess(time.monotonic() - start, 1.0,
                        "interrupt retries are not bounded")
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")),
                         {"owner": "first"})
        self.assertEqual(self.entries(), ["manifest.json"])

    def test_ordinary_write_oserror_becomes_state_error(self):
        self.res.write_manifest({"owner": "first"})

        def enospc(fd, view):
            raise OSError(28, "No space left on device")

        with mock.patch.object(state_mod.os, "write", enospc):
            with self.assertRaisesRegex(StateError, "cannot write manifest"):
                self.res.write_manifest({"owner": "second"})
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")),
                         {"owner": "first"})
        self.assertEqual(self.entries(), ["manifest.json"])


class TestDirFdCleanupCloses(StateFixture):
    """V4 BLOCK 2: cleanup-only directory FD closes must be best-effort.

    The reviewed code called ``os.close`` directly in cleanup ``finally``
    blocks: a failing close raw-raised OSError out of a successful operation,
    masked the primary StateError of a failed one, and could leak the child
    FD when the parent's close raised first. Cleanup closes — including
    ``ReservedRun.close`` — go through ``_close_quietly``; only the
    payload-temp close before publish stays fail-closed (write durability)."""

    def dir_fd_close_failure(self):
        """Patch os.open/os.close so every directory-FD close reports EIO
        *after* actually releasing the FD (no leak in the test itself)."""
        real_open, real_close = os.open, os.close
        dir_fds = set()

        def tracking_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_DIRECTORY:
                dir_fds.add(fd)
            return fd

        def failing_close(fd):
            real_close(fd)
            if fd in dir_fds:
                dir_fds.discard(fd)
                raise OSError(5, "Input/output error")

        return (mock.patch.object(state_mod.os, "open", tracking_open),
                mock.patch.object(state_mod.os, "close", failing_close))

    def test_close_failure_never_masks_a_successful_write(self):
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch_open, patch_close = self.dir_fd_close_failure()
        with patch_open, patch_close:
            with reserve_run("run-a", state_dir=self.state_dir) as res:
                path = res.write_manifest({"owner": "ok"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"owner": "ok"})
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_close_failure_never_masks_a_successful_reservation(self):
        patch_open, patch_close = self.dir_fd_close_failure()
        with patch_open, patch_close:
            res = reserve_run("run-b", state_dir=self.state_dir)
            res.close()
        self.assertTrue((runs_dir(self.state_dir) / "run-b").is_dir())

    def test_close_failure_never_masks_the_primary_state_error(self):
        with reserve_run("run-a", state_dir=self.state_dir):
            pass
        (runs_dir(self.state_dir) / "dryrun-evil").symlink_to(self.outside)
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch_open, patch_close = self.dir_fd_close_failure()
        with patch_open, patch_close:
            # The primary error (symlinked run dir) must surface even though
            # every directory-FD cleanup close fails afterwards.
            with self.assertRaisesRegex(StateError,
                                        "symlinked run directories"):
                open_dry_run("dryrun-evil", state_dir=self.state_dir)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_payload_temp_close_before_publish_stays_fail_closed(self):
        res = self.reserve("run-a")
        res.write_manifest({"owner": "first"})
        manifest = runs_dir(self.state_dir) / "run-a" / "manifest.json"
        real_open, real_close = os.open, os.close
        tmp_fds = set()

        def tracking_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if kwargs.get("dir_fd") is not None and \
                    os.fspath(path).endswith(".tmp"):
                tmp_fds.add(fd)
            return fd

        def failing_tmp_close(fd):
            real_close(fd)
            if fd in tmp_fds:
                tmp_fds.discard(fd)
                raise OSError(5, "Input/output error")

        with mock.patch.object(state_mod.os, "open", tracking_open), \
                mock.patch.object(state_mod.os, "close", failing_tmp_close):
            # A failed durability close must refuse to publish, not succeed
            # quietly: the previous manifest stays authoritative.
            with self.assertRaisesRegex(StateError, "cannot write manifest"):
                res.write_manifest({"owner": "second"})
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")),
                         {"owner": "first"})


class TestRealDirectorySubstitution(StateFixture):
    """V4 BLOCK 3: a swapped-in REAL directory must not receive writes.

    ``O_NOFOLLOW`` rejects symlink swaps, but the reviewed code never proved
    the opened directory was the same entry observed/created under the
    trusted parent FD: replacing the final state-root component (or ``runs``,
    or a run dir) with another real directory between mkdir/EEXIST and open
    silently redirected the write — no symlink involved. Every trusted open
    binds the observed ``(st_dev, st_ino)`` and rejects a mismatch. Swaps
    completed before the identity is first observed are outside this check
    by contract; swaps between observation and open are detected, and a
    failed verification never deletes the (possibly attacker-planted)
    entry."""

    def setUp(self):
        super().setUp()
        self.sentinel = self.outside / "sentinel.txt"
        self.sentinel.write_text("untouched", encoding="utf-8")

    def swap_for_real_dir_on_open(self, entry_name, victim):
        """Return an os.open patch that, exactly once, replaces ``victim``
        with a brand-new REAL directory right before ``entry_name`` is opened
        relative to a dirfd (i.e. after its identity was observed)."""
        real_open = os.open
        moved = self.base / f"moved-{entry_name}"
        state_box = {"done": False, "moved": moved}

        def swapping_open(path, flags, *args, **kwargs):
            if (not state_box["done"]
                    and kwargs.get("dir_fd") is not None
                    and os.fspath(path) == entry_name
                    and flags & os.O_DIRECTORY):
                state_box["done"] = True
                victim.rename(moved)
                victim.mkdir()  # a real directory: O_NOFOLLOW alone passes
            return real_open(path, flags, *args, **kwargs)

        return mock.patch.object(state_mod.os, "open", swapping_open), state_box

    def check_untouched(self, replacement, moved, moved_expected, before_fds):
        self.assertEqual([p.name for p in replacement.iterdir()], [],
                         "the swapped-in real directory received writes")
        self.assertEqual(sorted(p.name for p in moved.iterdir()),
                         moved_expected,
                         "the original directory was modified after the swap")
        self.assertEqual(self.sentinel.read_text(encoding="utf-8"), "untouched")
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_state_root_swap_between_observation_and_open_rejected(self):
        self.state_dir.mkdir()
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch, state_box = self.swap_for_real_dir_on_open(
            self.state_dir.name, self.state_dir)
        with patch:
            with self.assertRaisesRegex(StateError, "changed identity"):
                reserve_run("run-a", state_dir=self.state_dir)
        self.assertTrue(state_box["done"], "the race window was never exercised")
        self.check_untouched(self.state_dir, state_box["moved"], [], before_fds)

    def test_runs_root_swap_between_observation_and_open_rejected(self):
        with reserve_run("keep", state_dir=self.state_dir):
            pass
        runs = runs_dir(self.state_dir)
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch, state_box = self.swap_for_real_dir_on_open("runs", runs)
        with patch:
            with self.assertRaisesRegex(StateError, "changed identity"):
                reserve_run("run-b", state_dir=self.state_dir)
        self.assertTrue(state_box["done"], "the race window was never exercised")
        # The original runs root keeps exactly its reserved run, untouched.
        self.check_untouched(runs, state_box["moved"], ["keep"], before_fds)

    def test_run_dir_swap_between_creation_and_open_rejected_nothing_deleted(self):
        # The freshly reserved run directory is swapped for another real
        # directory between mkdir/observation and the verifying open: the
        # reservation must fail closed WITHOUT opening the replacement and
        # WITHOUT deleting it (it cannot be proven to belong to this
        # attempt).
        with reserve_run("keep", state_dir=self.state_dir):
            pass
        run_path = runs_dir(self.state_dir) / "run-a"
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch, state_box = self.swap_for_real_dir_on_open("run-a", run_path)
        with patch:
            with self.assertRaisesRegex(StateError, "changed identity"):
                reserve_run("run-a", state_dir=self.state_dir)
        self.assertTrue(state_box["done"], "the race window was never exercised")
        # The attacker replacement still exists, untouched and undeleted.
        self.assertTrue(run_path.is_dir())
        self.check_untouched(run_path, state_box["moved"], [], before_fds)

    def test_dry_run_reopen_swap_between_observation_and_open_rejected(self):
        with open_dry_run("dryrun-a", state_dir=self.state_dir) as res:
            res.write_manifest({"status": "dry-run"})
        run_path = runs_dir(self.state_dir) / "dryrun-a"
        before_fds = sorted(os.listdir("/proc/self/fd"))
        patch, state_box = self.swap_for_real_dir_on_open("dryrun-a", run_path)
        with patch:
            with self.assertRaisesRegex(StateError, "changed identity"):
                open_dry_run("dryrun-a", state_dir=self.state_dir)
        self.assertTrue(state_box["done"], "the race window was never exercised")
        self.check_untouched(run_path, state_box["moved"], ["manifest.json"],
                             before_fds)

    def test_reservation_stays_atomic_with_identity_binding(self):
        # The identity check must not weaken O_EXCL-style reservation: a
        # second reservation of the same id is still a collision.
        with reserve_run("run-a", state_dir=self.state_dir):
            pass
        with self.assertRaises(RunCollisionError):
            reserve_run("run-a", state_dir=self.state_dir)


class TestReservationIdentityBinding(StateFixture):
    """V5 BLOCK: manifests are bound to the reserved run inode, never a path.

    The reviewed flow was two independent path-based APIs: reserve_run()
    closed every FD, and the first write_manifest() re-traversed
    state/runs/run-id and trusted whatever real directory sat there when its
    first stat occurred. Replacing the reserved (empty) run directory with a
    planted real directory between the two calls made the planted directory
    receive the manifest, then rename it anywhere. Reservation now returns an
    owned ReservedRun holding the verified run-dir FD; pending and every
    later status update write through that same FD in one bounded lifetime.
    The honest guarantee is identity continuity (a same-UID process can
    still rename directories despite open FDs): the tool never accepts a
    SUBSTITUTE inode after reservation, and an unlinked reservation fails
    closed with StateError instead of writing anywhere."""

    def test_reviewer_repro_planted_replacement_gets_no_manifest(self):
        # Exact reviewer reproduction against the new API: reserve, replace
        # the reserved empty run directory with a planted real directory,
        # then write the pending manifest. The write must fail closed; the
        # planted directory must never contain a manifest, even after being
        # renamed back outside.
        res = self.reserve("run-a")
        r = runs_dir(self.state_dir) / "run-a"
        r.rmdir()
        planted = self.outside / "planted"
        planted.mkdir()
        planted.rename(r)
        with self.assertRaisesRegex(StateError, "unlinked"):
            res.write_manifest({"status": "pending"})
        escaped = self.outside / "escaped"
        r.rename(escaped)
        self.assertFalse((escaped / "manifest.json").exists())
        self.assertEqual(list(escaped.iterdir()), [])

    def test_state_root_replacement_before_pending_gets_no_manifest(self):
        # Replace the whole state tree after reservation but before the
        # pending write: the substitute tree at the original path must not
        # receive anything; the write follows the reserved inode into the
        # moved tree (identity continuity, not path trust).
        res = self.reserve("run-a")
        moved = self.base / "moved-state"
        self.state_dir.rename(moved)
        fake_run = runs_dir(self.state_dir) / "run-a"
        fake_run.mkdir(parents=True)
        res.write_manifest({"status": "pending"})
        self.assertEqual(list(fake_run.iterdir()), [],
                         "the substitute state tree received a manifest")
        written = json.loads(
            (moved / "runs" / "run-a" / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written["status"], "pending")

    def test_runs_root_replacement_before_pending_gets_no_manifest(self):
        res = self.reserve("run-a")
        runs = runs_dir(self.state_dir)
        moved = self.base / "moved-runs"
        runs.rename(moved)
        fake_run = runs / "run-a"
        fake_run.mkdir(parents=True)
        res.write_manifest({"status": "pending"})
        self.assertEqual(list(fake_run.iterdir()), [],
                         "the substitute runs tree received a manifest")
        written = json.loads(
            (moved / "run-a" / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written["status"], "pending")

    def test_run_replacement_between_pending_and_final_update(self):
        # Replace the run directory between the pending write and the
        # launched/failed update: the final update must land in the original
        # inode, never in the replacement.
        res = self.reserve("run-a")
        res.write_manifest({"status": "pending"})
        run_path = runs_dir(self.state_dir) / "run-a"
        moved = self.base / "moved-run"
        run_path.rename(moved)
        run_path.mkdir()  # planted real replacement at the reserved path
        res.write_manifest({"status": "launched"})
        self.assertEqual(list(run_path.iterdir()), [],
                         "the replacement inode received the final update")
        written = json.loads((moved / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(written["status"], "launched")

    def test_pending_and_final_writes_use_one_held_fd_no_reopen(self):
        res = self.reserve("run-a")
        dir_opens, tmp_dirfds = [], []
        real_open = os.open

        def recording_open(path, flags, *args, **kwargs):
            if flags & os.O_DIRECTORY:
                dir_opens.append(os.fspath(path))
            fd = real_open(path, flags, *args, **kwargs)
            if kwargs.get("dir_fd") is not None and \
                    os.fspath(path).endswith(".tmp"):
                tmp_dirfds.append(kwargs["dir_fd"])
            return fd

        with mock.patch.object(state_mod.os, "open", recording_open):
            res.write_manifest({"status": "pending"})
            res.write_manifest({"status": "launched"})

        self.assertEqual(dir_opens, [],
                         "a manifest write re-opened a directory by path")
        self.assertEqual(len(tmp_dirfds), 2)
        self.assertEqual(tmp_dirfds[0], tmp_dirfds[1],
                         "pending and final writes used different run FDs")
        st = os.fstat(tmp_dirfds[0])
        self.assertEqual((st.st_dev, st.st_ino), res.identity(),
                         "writes did not go through the reservation-bound inode")

    def test_collision_fails_before_opening_the_existing_run(self):
        with reserve_run("run-a", state_dir=self.state_dir) as res:
            path = res.write_manifest({"owner": "first"})
        opened = []
        real_open = os.open

        def recording_open(p, flags, *args, **kwargs):
            opened.append(os.fspath(p))
            return real_open(p, flags, *args, **kwargs)

        with mock.patch.object(state_mod.os, "open", recording_open):
            with self.assertRaises(RunCollisionError):
                reserve_run("run-a", state_dir=self.state_dir)
        self.assertNotIn("run-a", opened,
                         "a collision must fail without opening the existing run")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"owner": "first"})

    def test_close_is_idempotent_and_write_after_close_fails_handled(self):
        res = reserve_run("run-a", state_dir=self.state_dir)
        path = res.write_manifest({"status": "pending"})
        self.assertFalse(res.closed)
        res.close()
        res.close()  # idempotent: no raw close traceback, no error
        self.assertTrue(res.closed)
        with self.assertRaisesRegex(StateError, "closed"):
            res.write_manifest({"status": "launched"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"status": "pending"})

    def test_context_manager_closes_on_success_and_error(self):
        with reserve_run("run-a", state_dir=self.state_dir) as res:
            res.write_manifest({"status": "pending"})
        self.assertTrue(res.closed)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with reserve_run("run-b", state_dir=self.state_dir) as res2:
                raise RuntimeError("boom")
        self.assertTrue(res2.closed)

    def test_full_lifecycle_has_no_fd_delta(self):
        def open_fds():
            return sorted(os.listdir("/proc/self/fd"))

        before = open_fds()
        with reserve_run("run-a", state_dir=self.state_dir) as res:
            res.write_manifest({"status": "pending"})
            res.write_manifest({"status": "launched"})
        self.assertEqual(open_fds(), before)
        with self.assertRaises(RunCollisionError):
            reserve_run("run-a", state_dir=self.state_dir)
        self.assertEqual(open_fds(), before)
        with open_dry_run("dryrun-a", state_dir=self.state_dir) as res2:
            res2.write_manifest({"status": "dry-run"})
        self.assertEqual(open_fds(), before)


def dir_only_fsync_eio():
    """fsync stand-in: EIO only for directory FDs. In ``_publish_manifest``
    the only directory fsync is the run-directory sync AFTER ``os.replace``
    has published the manifest, so this injects a failure in exactly the
    post-publish window; the payload-file fsync before publish stays real."""
    real_fsync = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "Input/output error")
        return real_fsync(fd)

    return fsync


class TestPublishDurabilityUncertainty(StateFixture):
    """V6 BLOCKER: a run-directory fsync failure AFTER the publish rename
    must not be reported like a pre-publish failure. The new manifest is
    already atomically visible and the previous one is gone; only rename
    durability across a crash or power loss is unconfirmed.
    :class:`StateCommitUncertain` carries exactly that contract; every
    failure before the rename stays a plain :class:`StateError` and
    preserves the previously published manifest."""

    def setUp(self):
        super().setUp()
        self.res = self.reserve("run-a")
        self.run_dir = runs_dir(self.state_dir) / "run-a"
        self.manifest = self.run_dir / "manifest.json"

    def read_current(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def test_post_publish_dir_fsync_failure_is_commit_uncertain(self):
        # pending -> launched: the launched payload is already published
        # when the directory sync fails, so the specific subclass is raised
        # and the manifest reads 'launched', never 'pending'.
        self.res.write_manifest({"status": "pending"})
        with mock.patch.object(state_mod.os, "fsync", dir_only_fsync_eio()):
            with self.assertRaises(StateCommitUncertain) as ctx:
                self.res.write_manifest({"status": "launched"})
        self.assertEqual(self.read_current()["status"], "launched")
        msg = str(ctx.exception)
        self.assertIn(str(self.manifest), msg)
        self.assertIn("Input/output error", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("visible", msg)
        self.assertIn("unconfirmed", msg)
        self.assertIsInstance(ctx.exception, StateError)
        self.assertEqual(ctx.exception.__cause__.errno, errno.EIO)

    def test_payload_fsync_failure_before_publish_stays_plain_state_error(self):
        # The same EIO on the payload-file fsync happens BEFORE the rename:
        # plain StateError, previous manifest preserved, own temp removed.
        self.res.write_manifest({"status": "pending"})
        real_fsync = os.fsync

        def file_only_fsync_eio(fd):
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "Input/output error")
            return real_fsync(fd)

        with mock.patch.object(state_mod.os, "fsync", file_only_fsync_eio):
            with self.assertRaisesRegex(StateError, "cannot write manifest") as ctx:
                self.res.write_manifest({"status": "launched"})
        self.assertNotIsInstance(ctx.exception, StateCommitUncertain)
        self.assertEqual(self.read_current()["status"], "pending")
        self.assertEqual([p.name for p in self.run_dir.iterdir()],
                         ["manifest.json"])

    def test_replace_failure_stays_plain_state_error(self):
        self.res.write_manifest({"status": "pending"})

        def failing_replace(*args, **kwargs):
            raise OSError(errno.EIO, "Input/output error")

        with mock.patch.object(state_mod.os, "replace", failing_replace):
            with self.assertRaisesRegex(StateError, "cannot write manifest") as ctx:
                self.res.write_manifest({"status": "launched"})
        self.assertNotIsInstance(ctx.exception, StateCommitUncertain)
        self.assertEqual(self.read_current()["status"], "pending")
        self.assertEqual([p.name for p in self.run_dir.iterdir()],
                         ["manifest.json"])

    def test_commit_uncertain_leaks_no_fd_and_no_temp(self):
        self.res.write_manifest({"status": "pending"})
        before = sorted(os.listdir("/proc/self/fd"))
        with mock.patch.object(state_mod.os, "fsync", dir_only_fsync_eio()):
            with self.assertRaises(StateCommitUncertain):
                self.res.write_manifest({"status": "launched"})
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)
        # The temp entry was consumed by the successful rename; nothing else
        # may remain in the run directory.
        self.assertEqual([p.name for p in self.run_dir.iterdir()],
                         ["manifest.json"])

    def test_uncertainty_carries_bound_identity_and_display_path(self):
        # Even without any rename, the report must be identity-first: the
        # bound (dev, ino) as attributes and in the text, and the path
        # labelled as the reservation-time display path.
        dev, ino = self.res.identity()
        with mock.patch.object(state_mod.os, "fsync", dir_only_fsync_eio()):
            with self.assertRaises(StateCommitUncertain) as ctx:
                self.res.write_manifest({"status": "launched"})
        exc = ctx.exception
        self.assertEqual((exc.dev, exc.ino), (dev, ino))
        self.assertEqual(exc.display_path, self.manifest)
        msg = str(exc)
        self.assertIn(f"dev={dev}", msg)
        self.assertIn(f"ino={ino}", msg)
        self.assertIn("bound run-directory inode", msg)
        self.assertIn("reservation-time display path", msg)

    def test_replace_completed_before_injected_fsync_failure(self):
        # Ordering evidence: the injected EIO fires only after os.replace
        # has already run — the failure window is strictly post-publish.
        events = []
        real_replace = os.replace
        broken_fsync = dir_only_fsync_eio()

        def recording_replace(*args, **kwargs):
            events.append("replace")
            return real_replace(*args, **kwargs)

        def recording_fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                events.append("dir-fsync")
            return broken_fsync(fd)

        with mock.patch.object(state_mod.os, "replace", recording_replace), \
                mock.patch.object(state_mod.os, "fsync", recording_fsync):
            with self.assertRaises(StateCommitUncertain):
                self.res.write_manifest({"status": "launched"})
        self.assertEqual(events, ["replace", "dir-fsync"])


class TestBoundIdentityReporting(StateFixture):
    """V7 BLOCKER: a post-publish durability report must name the bound
    run-directory inode, never present the reservation-time display path as
    the manifest's current location. ``ReservedRun.path`` is display-only:
    a same-UID process can rename the run directory despite the held FD and
    plant a real replacement at the old path. The reviewed message said the
    manifest at the old path was 'currently visible', pointing recovery at
    the planted replacement. The combined reproduction: pending written,
    run directory renamed away, empty replacement planted at the old path,
    launched publish succeeds through the held FD (landing in the moved
    original), and the post-publish run-directory fsync fails with EIO."""

    def test_combined_rename_plant_fsync_eio_reports_bound_identity(self):
        res = self.reserve("run-a")
        res.write_manifest({"status": "pending"})
        old_run = runs_dir(self.state_dir) / "run-a"
        claimed = old_run / "manifest.json"
        moved = self.outside / "moved-run"
        old_run.rename(moved)
        old_run.mkdir()  # planted empty real replacement at the old path
        dev, ino = res.identity()

        path_opens, path_stats = [], []
        real_open, real_stat = os.open, os.stat

        def recording_open(path, flags, *args, **kwargs):
            if kwargs.get("dir_fd") is None:
                path_opens.append(os.fspath(path))
            return real_open(path, flags, *args, **kwargs)

        def recording_stat(path, *args, **kwargs):
            path_stats.append(os.fspath(path))
            return real_stat(path, *args, **kwargs)

        before_fds = sorted(os.listdir("/proc/self/fd"))
        with mock.patch.object(state_mod.os, "fsync", dir_only_fsync_eio()), \
                mock.patch.object(state_mod.os, "open", recording_open), \
                mock.patch.object(state_mod.os, "stat", recording_stat):
            with self.assertRaises(StateCommitUncertain) as ctx:
                res.write_manifest({"status": "launched"})

        # Data behavior (unchanged V5/V6 semantics): the launched manifest
        # followed the reserved inode into the moved directory; the claimed
        # (old) path has no manifest and the planted replacement is
        # untouched.
        self.assertFalse(claimed.exists())
        self.assertEqual(list(old_run.iterdir()), [])
        written = json.loads((moved / "manifest.json").read_text("utf-8"))
        self.assertEqual(written["status"], "launched")
        st = os.stat(moved)
        self.assertEqual((st.st_dev, st.st_ino), (dev, ino))
        self.assertEqual([p.name for p in moved.iterdir()], ["manifest.json"])

        # Report behavior (V7): the bound identity is carried as attributes
        # and named in the text; the old path appears only labelled as the
        # reservation-time display path that may be stale.
        exc = ctx.exception
        self.assertEqual((exc.dev, exc.ino), (dev, ino))
        self.assertEqual(exc.display_path, claimed)
        msg = str(exc)
        self.assertIn(f"dev={dev}", msg)
        self.assertIn(f"ino={ino}", msg)
        self.assertIn("bound run-directory inode", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("unconfirmed", msg)
        self.assertIn("reservation-time display path", msg)
        self.assertIn("may no longer resolve", msg)
        # Never present the old path as the manifest's current location.
        self.assertNotIn("currently visible", msg)
        self.assertNotIn(f"manifest {claimed} was atomically published", msg)
        self.assertNotIn(f"visible at {claimed}", msg)
        # No manifest payload text in the report.
        self.assertNotIn('"status"', msg)

        # The identity in the report came from the held FD: the failing
        # write performed no path-based open or stat at all, so neither the
        # planted replacement nor the moved original was re-traversed.
        self.assertEqual(path_opens, [])
        self.assertEqual(path_stats, [])
        # No FD or temp-file leak on the uncertainty path.
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)


class TestWritePrivateFile(StateFixture):
    """0.3.0b1 payload mechanism: run-scoped private files are created
    exclusively (0600, O_NOFOLLOW) through the held reservation FD."""

    def test_writes_exact_bytes_with_0600_exclusively(self):
        res = self.reserve("run-payload")
        data = "task text — exact bytes ✓\n".encode("utf-8")
        path = res.write_private_file("task.payload", data)
        self.assertEqual(path, res.path / "task.payload")
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        # Exclusive: a second write to the same name fails closed and the
        # original bytes survive.
        with self.assertRaises(StateError):
            res.write_private_file("task.payload", b"other")
        self.assertEqual(path.read_bytes(), data)

    def test_rejects_unsafe_names(self):
        res = self.reserve("run-names")
        for bad in ("../escape", "a/b", "", ".", "..", "task\x00x", "task\n"):
            with self.subTest(name=bad):
                with self.assertRaises(StateError):
                    res.write_private_file(bad, b"x")

    def test_requires_the_held_reservation_fd(self):
        res = self.reserve("run-closed")
        res.close()
        with self.assertRaises(StateError):
            res.write_private_file("task.payload", b"x")

    def test_never_follows_a_planted_symlink(self):
        res = self.reserve("run-symlink")
        victim = self.outside / "victim"
        victim.write_text("victim\n", encoding="utf-8")
        (res.path / "task.payload").symlink_to(victim)
        with self.assertRaises(StateError):
            res.write_private_file("task.payload", b"attack")
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim\n")

    def test_leaks_no_fd(self):
        before = sorted(os.listdir("/proc/self/fd"))
        res = reserve_run("run-fd", state_dir=self.state_dir)
        res.write_private_file("brief.payload", b"brief\n")
        res.close()
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)


if __name__ == "__main__":
    unittest.main()
