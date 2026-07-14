"""Run metadata and state directory helpers (Tasks 4-5).

Run manifests live under ``<state>/runs/<run-id>/manifest.json``. Manifests
carry hashes and paths only — never prompt contents, brief text, credentials,
or terminal history.

Safety contract:

- run ids are validated against a strict whole-string allowlist (no path
  separators, ``.``/``..``, whitespace, control characters, trailing
  newlines, or excessive length);
- the state-root path is interpreted **lexically** (made absolute without
  following symlinks) and trusted only via directory file descriptors:
  starting from the filesystem root, every component is created/opened
  relative to its parent's FD with ``O_DIRECTORY | O_NOFOLLOW``. A symlink
  anywhere in the state-root path — including the state root's final
  component, the literal ``runs`` child, and each run directory — is
  rejected with :class:`StateError`, never dereferenced as a write base.
  Explicitly symlinked state directories are therefore unsupported by
  contract: point the tool at the real directory path instead. There is no
  resolve-then-mutate window: no mutation ever uses a re-traversable path,
  only the already-trusted FDs;
- every trusted directory open additionally binds the *identity* of the
  entry it observed: the entry is stat'd (non-following, relative to the
  already-trusted parent FD) after mkdir/EEXIST, opened with
  ``O_DIRECTORY | O_NOFOLLOW`` relative to the same parent, and the opened
  FD's ``fstat`` must match the observed ``(st_dev, st_ino)``. Swapping the
  entry for another **real** directory (no symlink involved) between
  observation and open is therefore detected and rejected; a swap that
  completes before the identity is first observed is outside this check —
  the observed directory simply becomes the trusted one, exactly as if it
  had existed all along (mkdir/EEXIST already accepts pre-existing
  directories). No path-based stat or open ever happens after trust is
  established;
- launch runs are reserved atomically (``mkdir`` relative to the trusted
  runs FD), so two launches can never share a run directory or overwrite
  each other's manifest;
- reservation returns an **owned handle** (:class:`ReservedRun`) that keeps
  the verified run-directory FD open and identity-bound
  (``st_dev``/``st_ino``) from reservation through every manifest write.
  There is no path-based manifest API: pending and later status updates go
  through :meth:`ReservedRun.write_manifest` on the same held FD, so a
  substitute directory swapped in at the run path *after* reservation can
  never receive a manifest. An arbitrary same-UID process can still rename
  the real directory despite the open FD — the guarantee is identity
  continuity (writes follow the reserved inode, never a replacement), not
  OS-level immovability. If the reserved directory is unlinked, the next
  write fails closed with :class:`StateError` instead of writing an
  orphaned manifest. Deterministic dry-runs use the disjoint ``dryrun-``
  namespace via :func:`open_dry_run`, which is open-or-create by design but
  writes through the same one-lifetime held-FD handle;
- if verifying/opening a freshly reserved directory fails, the reservation
  fails closed and deletes nothing: an entry that failed verification
  cannot be proven to belong to this attempt, so a possible attacker
  replacement is never removed (a leftover name simply stays a collision);
- manifest writes are atomic and writer-private: each writer creates its
  own unpredictable ``.manifest-<random>.tmp`` entry with
  ``O_CREAT | O_EXCL | O_NOFOLLOW`` in the trusted run-dir FD, writes the
  full payload (short-write safe: partial writes continue, a zero-progress
  ``os.write`` fails immediately instead of spinning, ``EINTR`` retries are
  bounded), fsyncs, and closes it **before** publishing it over
  ``manifest.json`` with ``os.replace`` relative to the same FD. Concurrent
  writers are last-writer-wins, and every observable ``manifest.json`` is
  one complete payload that can no longer change after publish. A writer
  that fails BEFORE the publish rename removes only its own temp entry and
  leaves the previously published manifest unchanged — that preservation
  is limited to pre-publish failures; a crashed writer may leave a stale
  ``.manifest-*.tmp`` behind, which is never adopted or deleted by other
  writers;
- if the publish rename has completed but the run-directory fsync that
  follows it fails, the new manifest is already atomically visible in the
  **bound run-directory inode** (the reservation's ``st_dev``/``st_ino``,
  wherever that directory currently resides) and the previous one is gone
  from it; only durability of the rename across a crash or power loss is
  unconfirmed. This surfaces as :class:`StateCommitUncertain` (a
  :class:`StateError` subclass) carrying the bound ``(dev, ino)`` so
  callers never mistake it for a pre-publish failure, never claim the
  previous record still stands, and never point recovery at the
  reservation-time display path — which a same-UID rename may have made
  stale (and which may now name a planted replacement). Identity in the
  report comes from the held FD, never from re-traversing the path;
- all directory and temp FDs are closed on success and failure. Closing a
  cleanup-only directory FD is best-effort (:func:`_close_quietly`): a
  close failure there never masks the primary result and never escapes as
  a raw ``OSError``. The payload temp FD's close before publish stays
  fail-closed because it is part of write durability;
- filesystem failures surface as :class:`StateError`, never raw ``OSError``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat as stat_mod
from pathlib import Path


class StateError(ValueError):
    """Run state could not be safely validated, reserved, or written."""


class RunCollisionError(StateError):
    """The run id is already reserved by another run."""


class StateCommitUncertain(StateError):
    """The manifest was atomically published; its durability is unconfirmed.

    Raised only after ``os.replace`` has completed: the new, complete
    manifest is atomically visible as the ``manifest.json`` entry of the
    **bound run-directory inode** (the ``st_dev``/``st_ino`` held by the
    reservation, carried here as :attr:`dev`/:attr:`ino`), and the
    previously published manifest is gone from that inode. The
    run-directory fsync that follows the publish failed, so whether the
    rename survives a crash or power loss is unconfirmed. This is never
    raised for a failure before the publish rename — those stay plain
    :class:`StateError` and preserve the prior manifest on the bound inode.

    :attr:`display_path` is the reservation-time display path only: a
    same-UID process can rename the run directory despite the held FD, so
    the path may no longer resolve to the bound inode (or may resolve to a
    planted replacement). The message and attributes report identity from
    the held FD, never from re-traversing the path, and never claim the
    display path currently contains the manifest. The message carries the
    bound identity, the display path (labelled as such), and the underlying
    OS error only — never prompt, task, brief, or secret contents.
    """

    def __init__(self, message: str, *, dev: int | None = None,
                 ino: int | None = None,
                 display_path: Path | None = None):
        super().__init__(message)
        self.dev = dev
        self.ino = ino
        self.display_path = display_path


DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "fable-session"

# Allowlist for run directory names: leading alphanumeric, then letters,
# digits, '_' or '-', bounded length. Everything else — separators, dots,
# whitespace, control characters — is rejected. Checked with fullmatch():
# unlike '$', which matches before one trailing newline, the whole string
# must satisfy the allowlist.
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")

# Allowlist for run-scoped private file names (payload files): one path
# component, leading alphanumeric, then letters/digits/'.'/'_'/'-'. A
# leading dot (and thus '.'/'..') is rejected by the first class.
_PRIVATE_FILENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

# Directory opens never follow a symlink in the final component: a swapped
# entry fails with ELOOP instead of silently redirecting writes.
_DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

# O_EXCL temp creation retries with a fresh random name on the (theoretical)
# collision before giving up.
_TMP_ATTEMPTS = 5

# Python already retries EINTR inside os.write (PEP 475) unless a signal
# handler raises, so a surfaced InterruptedError is rare; this bound on
# consecutive no-progress interrupts only guarantees the write loop
# terminates against a pathological FD.
_MAX_WRITE_INTERRUPTS = 100


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise StateError(
            f"unsafe run id {run_id!r}: run ids must exactly match "
            f"{_RUN_ID_RE.pattern} (no path separators, dots, whitespace, "
            "or control characters)"
        )
    return run_id


def runs_dir(state_dir: Path | None = None) -> Path:
    return (state_dir or DEFAULT_STATE_DIR) / "runs"


def _close_quietly(fd: int) -> None:
    """Close a cleanup-only FD (read-only directory FDs, or a payload temp
    that is already being discarded on failure); a close failure (EBADF/EIO)
    must never mask the primary result or escape as a raw OSError. Never use
    this for the payload temp close before publish — that close is part of
    write durability and must stay fail-closed."""
    try:
        os.close(fd)
    except OSError:
        pass


def _write_all(fd: int, data: bytes, path: Path) -> None:
    """Write all of ``data`` to ``fd``, short-write safe and never spinning.

    Ordinary partial writes continue from the first unwritten byte. A zero
    (or negative) return is no progress — retrying could spin forever — so it
    fails immediately as a handled :class:`StateError`. ``InterruptedError``
    is retried up to :data:`_MAX_WRITE_INTERRUPTS` consecutive times (any
    byte of progress resets the count); every other ``OSError`` becomes a
    :class:`StateError`.
    """
    view = memoryview(data)
    interrupts = 0
    while view:
        try:
            written = os.write(fd, view)
        except InterruptedError as exc:
            interrupts += 1
            if interrupts > _MAX_WRITE_INTERRUPTS:
                raise StateError(
                    f"cannot write manifest {path}: os.write was interrupted "
                    f"{interrupts} consecutive times without progress"
                ) from exc
            continue
        except OSError as exc:
            raise StateError(f"cannot write manifest {path}: {exc}") from exc
        if written <= 0:
            raise StateError(
                f"cannot write manifest {path}: os.write made no progress "
                f"(returned {written!r} with {len(view)} bytes remaining)"
            )
        interrupts = 0
        view = view[written:]


def _open_verified_dir(entry: str, parent_fd: int, what: str, note: str) -> int:
    """Open ``entry`` under the trusted ``parent_fd``, binding its identity.

    ``O_NOFOLLOW`` alone rejects symlink swaps but cannot detect the entry
    being replaced by another **real** directory between mkdir/EEXIST and
    open. So the entry's identity is observed first with a non-following,
    dirfd-relative stat, the open uses ``O_DIRECTORY | O_NOFOLLOW`` relative
    to the same parent, and the opened FD's ``fstat`` must match the observed
    ``(st_dev, st_ino)`` or the FD is closed and the open rejected. A swap
    completed before the identity is first observed is outside this check
    (the observed directory becomes the trusted one, as if it had always
    existed); a swap between observation and open is detected. Neither step
    uses a re-traversable path.
    """
    try:
        expected = os.stat(entry, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise StateError(f"cannot inspect {what} ({note}): {exc}") from exc
    if not stat_mod.S_ISDIR(expected.st_mode):
        raise StateError(
            f"{what} is not a real directory ({note}): the entry is a "
            "symlink or non-directory"
        )
    try:
        fd = os.open(entry, _DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise StateError(
            f"{what} is not a real directory ({note}): {exc}"
        ) from exc
    try:
        actual = os.fstat(fd)
    except OSError as exc:
        _close_quietly(fd)
        raise StateError(f"cannot verify identity of {what}: {exc}") from exc
    if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
        _close_quietly(fd)
        raise StateError(
            f"{what} changed identity between observation and open "
            "(real-directory substitution is rejected)"
        )
    return fd


def _open_state_root(state_dir: Path | None) -> int:
    """Open a trusted FD for the state root by component-wise traversal.

    Trust is anchored at the filesystem root: each component of the
    lexically-absolute state-root path is created (if missing) and opened
    relative to its parent's FD with ``O_DIRECTORY | O_NOFOLLOW``. A symlink
    component anywhere in the path — persisted or swapped in mid-traversal —
    fails the ``O_NOFOLLOW`` open and is rejected; explicitly symlinked state
    directories are unsupported (pass the real path). The path is never
    re-traversed after this: all mutations happen relative to the returned
    FD, so a later path swap cannot redirect any write.
    """
    raw = state_dir if state_dir is not None else DEFAULT_STATE_DIR
    # Lexical normalization only (no symlink resolution): every component is
    # then proven to be a real directory, so the lexical and physical paths
    # coincide by construction.
    root = Path(os.path.abspath(os.fspath(raw)))
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise StateError(
            f"cannot open filesystem root while trusting state root {root}: {exc}"
        ) from exc
    so_far = Path("/")
    try:
        for part in root.parts[1:]:
            so_far = so_far / part
            try:
                os.mkdir(part, dir_fd=fd)
            except FileExistsError:
                pass
            except OSError as exc:
                raise StateError(
                    f"cannot create state root component {so_far}: {exc}"
                ) from exc
            next_fd = _open_verified_dir(
                part, fd,
                f"state root component {so_far}",
                "symlinked state directories are rejected",
            )
            _close_quietly(fd)
            fd = next_fd
        return fd
    except BaseException:
        _close_quietly(fd)
        raise


def _open_runs_root(state_dir: Path | None) -> int:
    """Open a trusted FD for the literal ``runs`` child of the state root.

    The state root FD comes from :func:`_open_state_root`; ``runs`` must be
    a real directory entry of it. A symlinked ``runs`` (persisted or planted
    between mkdir and open) fails the ``O_NOFOLLOW`` open and is rejected.
    Every later mutation happens relative to the returned FD, which pins the
    real directory even if the path is swapped afterwards.
    """
    root = Path(os.path.abspath(os.fspath(state_dir or DEFAULT_STATE_DIR)))
    root_fd = _open_state_root(state_dir)
    try:
        try:
            os.mkdir("runs", dir_fd=root_fd)
        except FileExistsError:
            pass
        except OSError as exc:
            raise StateError(f"cannot create runs root {root / 'runs'}: {exc}") from exc
        return _open_verified_dir(
            "runs", root_fd,
            f"runs root {root / 'runs'} under the canonical state root",
            "symlinked runs roots are rejected",
        )
    finally:
        _close_quietly(root_fd)


def _open_run_dir(run_id: str, runs_fd: int, run_dir: Path) -> int:
    """Open (creating if needed) ``run_id`` under the trusted runs FD.

    ``O_NOFOLLOW`` rejects a symlinked run directory — it can neither escape
    the state root nor hijack a sibling run — and the returned FD is the only
    base for the manifest write.
    """
    try:
        os.mkdir(run_id, dir_fd=runs_fd)
    except FileExistsError:
        pass
    except OSError as exc:
        raise StateError(f"cannot create run directory {run_dir}: {exc}") from exc
    return _open_verified_dir(
        run_id, runs_fd,
        f"run directory {run_dir} under the canonical runs root",
        "symlinked run directories are rejected",
    )


class ReservedRun:
    """Owned handle binding one run's identity from reservation to close.

    The handle holds the verified run-directory FD opened by
    :func:`reserve_run` / :func:`open_dry_run` plus the identity
    (``st_dev``/``st_ino``) it was bound to. Every manifest write goes
    through this FD via :meth:`write_manifest`; nothing re-traverses the
    run path after construction, so a substitute directory swapped in at
    the old path can never receive a manifest. A same-UID process can still
    rename the real directory (an open FD does not pin a name); writes then
    follow the reserved inode wherever it moved — identity continuity, not
    immovability. If the reserved directory is unlinked or the FD becomes
    unusable, the next write fails closed with :class:`StateError`.

    ``path`` is the display path recorded at reservation time, for
    reporting and diagnostics only — it is never used as a write base.
    Use as a context manager or call :meth:`close`; close is idempotent,
    best-effort, and never raises.
    """

    def __init__(self, run_id: str, path: Path, fd: int, dev: int, ino: int):
        self.run_id = run_id
        self.path = path
        self._fd = fd
        self._dev = dev
        self._ino = ino

    @property
    def manifest_path(self) -> Path:
        return self.path / "manifest.json"

    @property
    def closed(self) -> bool:
        return self._fd < 0

    def identity(self) -> tuple[int, int]:
        """The bound ``(st_dev, st_ino)``, for assertions and diagnostics."""
        return (self._dev, self._ino)

    def _held_fd(self) -> int:
        if self._fd < 0:
            raise StateError(
                f"run '{self.run_id}' reservation is closed: manifest writes "
                "require the held run-directory FD"
            )
        try:
            st = os.fstat(self._fd)
        except OSError as exc:
            raise StateError(
                f"run '{self.run_id}' reservation FD is unusable: {exc}"
            ) from exc
        if (st.st_dev, st.st_ino) != (self._dev, self._ino):
            raise StateError(
                f"run '{self.run_id}' reservation FD no longer matches the "
                "identity bound at reservation"
            )
        if st.st_nlink == 0:
            raise StateError(
                f"run directory {self.path} was unlinked after reservation; "
                "refusing to write a manifest to an orphaned directory"
            )
        return self._fd

    def write_private_file(self, name: str, data: bytes) -> Path:
        """Create *name* exclusively inside the bound run directory and
        durably write *data* (mode 0600, ``O_EXCL | O_NOFOLLOW``, via the
        held run-directory FD — never a re-traversed path).

        Used for run-scoped private payload files (the brief/task prompt
        bytes the capture wrapper verifies by hash). An existing entry —
        including a planted symlink — is never overwritten, adopted, or
        followed; the write fails closed as a :class:`StateError`."""
        if not isinstance(name, str) or not _PRIVATE_FILENAME_RE.fullmatch(name):
            raise StateError(
                f"unsafe private file name {name!r}: names must exactly "
                f"match {_PRIVATE_FILENAME_RE.pattern} (single path "
                "component; no separators, whitespace, or control characters)"
            )
        dir_fd = self._held_fd()
        display = self.path / name
        try:
            fd = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=dir_fd,
            )
        except OSError as exc:
            raise StateError(
                f"cannot create private file {display} exclusively ({exc}); "
                "existing entries and symlinks are never overwritten, "
                "adopted, or followed"
            ) from exc
        try:
            try:
                _write_all(fd, data, display)
                os.fsync(fd)
            except OSError as exc:
                raise StateError(
                    f"cannot write private file {display}: {exc}"
                ) from exc
        finally:
            _close_quietly(fd)
        return display

    def write_manifest(self, manifest: dict) -> Path:
        """Atomically publish ``manifest`` through the held run FD.

        The returned path is the reservation-time display path; the write
        itself lands in the reserved inode, never wherever that path now
        points. Raises :class:`StateCommitUncertain` — carrying the bound
        ``(dev, ino)`` and the display path labelled as possibly stale —
        when the manifest was atomically published to the bound inode but
        the run-directory sync that follows failed; every pre-publish
        failure is a plain :class:`StateError` that leaves the prior
        manifest in place on the bound inode.
        """
        fd = self._held_fd()
        data = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
        _publish_manifest(fd, data, self.manifest_path, (self._dev, self._ino))
        return self.manifest_path

    def close(self) -> None:
        fd, self._fd = self._fd, -1
        if fd >= 0:
            _close_quietly(fd)

    def __enter__(self) -> "ReservedRun":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def _bind_reservation(run_id: str, run_dir: Path, fd: int) -> ReservedRun:
    """Bind the verified run-dir FD's identity into an owned handle."""
    try:
        st = os.fstat(fd)
    except OSError as exc:
        _close_quietly(fd)
        raise StateError(
            f"cannot bind identity of run directory {run_dir}: {exc}"
        ) from exc
    return ReservedRun(run_id, run_dir, fd, st.st_dev, st.st_ino)


def reserve_run(run_id: str, state_dir: Path | None = None) -> ReservedRun:
    """Atomically reserve a NEW run directory and return the owned handle.

    An existing entry of any kind is a collision (:class:`RunCollisionError`)
    and is never opened or modified. The fresh directory is verified and
    opened immediately (dirfd-relative, ``O_NOFOLLOW``, identity-bound); on
    verification failure the reservation fails closed and deletes nothing —
    an entry that failed verification cannot be proven to belong to this
    attempt, so a possible attacker replacement is never removed (the
    leftover name simply stays a collision).
    """
    validate_run_id(run_id)
    run_dir = runs_dir(state_dir) / run_id
    runs_fd = _open_runs_root(state_dir)
    try:
        try:
            os.mkdir(run_id, dir_fd=runs_fd)
        except FileExistsError as exc:
            raise RunCollisionError(f"run id '{run_id}' is already reserved") from exc
        except OSError as exc:
            raise StateError(f"cannot reserve run directory {run_dir}: {exc}") from exc
        fd = _open_verified_dir(
            run_id, runs_fd,
            f"run directory {run_dir} under the canonical runs root",
            "symlinked run directories are rejected",
        )
    finally:
        _close_quietly(runs_fd)
    return _bind_reservation(run_id, run_dir, fd)


_DRY_RUN_PREFIX = "dryrun-"


def open_dry_run(run_id: str, state_dir: Path | None = None) -> ReservedRun:
    """Open-or-create the deterministic dry-run directory and return the handle.

    Only the ``dryrun-`` namespace may take this open-or-create path:
    identical inputs deterministically rewrite their own byte-identical
    manifest by design, and the namespace is disjoint from launch ids
    (which start with a UTC timestamp). Launch runs must go through
    :func:`reserve_run`, whose collision semantics stay exclusive. All
    writes still happen through the one verified held FD of the returned
    handle within its bounded lifetime.
    """
    validate_run_id(run_id)
    if not run_id.startswith(_DRY_RUN_PREFIX):
        raise StateError(
            f"run id '{run_id}' is not a dry-run id: only "
            f"'{_DRY_RUN_PREFIX}*' ids may use the open-or-create dry-run "
            "path; launch runs must be reserved exclusively with reserve_run()"
        )
    run_dir = runs_dir(state_dir) / run_id
    runs_fd = _open_runs_root(state_dir)
    try:
        fd = _open_run_dir(run_id, runs_fd, run_dir)
    finally:
        _close_quietly(runs_fd)
    return _bind_reservation(run_id, run_dir, fd)


def _publish_manifest(run_fd: int, data: bytes, path: Path,
                      identity: tuple[int, int]) -> None:
    """Write ``data`` to a writer-private temp entry and atomically publish
    it as ``manifest.json``, all relative to the trusted run-dir FD.

    ``identity`` is the reservation-bound ``(st_dev, st_ino)`` of ``run_fd``
    (already re-verified against the held FD by the caller); it is used only
    to report *where* a publish landed, never derived by re-traversing
    ``path``, which is display-only and may be stale after a same-UID
    rename. The temp name is unpredictable and created with
    ``O_EXCL | O_NOFOLLOW``: no pre-planted entry (file or symlink) can
    receive the payload, and concurrent writers can never unlink or publish
    each other's in-flight temp. The payload is fully written, fsynced, and
    closed before the ``os.replace`` publish, so every observable
    ``manifest.json`` is one complete, no-longer-mutable payload (last
    writer wins). On failure BEFORE the publish rename only this writer's
    own temp entry is removed and the previously published manifest is
    unchanged; once the rename has completed, a failing run-directory fsync
    raises :class:`StateCommitUncertain` — the new manifest is already
    visible in the bound inode, only its durability across a crash or power
    loss is unconfirmed.
    """
    tmp_fd = -1
    tmp_name = None
    for _ in range(_TMP_ATTEMPTS):
        candidate = f".manifest-{secrets.token_hex(16)}.tmp"
        try:
            tmp_fd = os.open(
                candidate,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=run_fd,
            )
            tmp_name = candidate
            break
        except FileExistsError:
            continue
        except OSError as exc:
            raise StateError(
                f"cannot create exclusive manifest temp file for {path}: {exc}"
            ) from exc
    if tmp_name is None:
        raise StateError(
            f"cannot create exclusive manifest temp file for {path}: every "
            f"random candidate name already existed after {_TMP_ATTEMPTS} attempts"
        )
    try:
        _write_all(tmp_fd, data, path)
        os.fsync(tmp_fd)
        # This close is part of write durability (the payload must be fully
        # handed to the filesystem before publish), so it stays fail-closed.
        os.close(tmp_fd)
        tmp_fd = -1
        # os.replace never follows a symlink at the destination: it replaces
        # the directory entry itself, inside the trusted FD.
        os.replace(tmp_name, "manifest.json",
                   src_dir_fd=run_fd, dst_dir_fd=run_fd)
    except (OSError, StateError) as exc:
        # Discard-only cleanup: never publish, remove only this writer's own
        # temp entry, and leave the previously published manifest unchanged.
        if tmp_fd != -1:
            _close_quietly(tmp_fd)
        try:
            os.unlink(tmp_name, dir_fd=run_fd)
        except OSError:
            pass
        if isinstance(exc, StateError):
            raise
        raise StateError(f"cannot write manifest {path}: {exc}") from exc
    try:
        # The rename itself reaches disk before success is reported.
        os.fsync(run_fd)
    except OSError as exc:
        # The publish rename already completed: the new manifest is
        # atomically visible in the bound run-directory inode and the
        # previous one is gone from it. Only durability of the rename
        # across a crash or power loss is unconfirmed, so this must never
        # look like a pre-publish failure — and it must never claim the
        # reservation-time path currently holds the manifest, because a
        # same-UID rename may have moved the bound directory and a
        # replacement may sit at that path now.
        dev, ino = identity
        raise StateCommitUncertain(
            f"a complete manifest was atomically published to the bound "
            f"run-directory inode (dev={dev}, ino={ino}) and is visible as "
            f"that directory's manifest.json wherever the directory "
            f"currently resides, but syncing the run directory afterwards "
            f"failed ({exc}); durability of the publish across a crash or "
            f"power loss is unconfirmed. Note {path} is the "
            f"reservation-time display path only and may no longer resolve "
            f"to the bound inode after a rename or replacement",
            dev=dev, ino=ino, display_path=path,
        ) from exc
