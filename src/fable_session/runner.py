"""Deterministic Claude Code runner: dry-run and explicit launch (Tasks 4-5).

``fable-session run`` resolves a registered project, builds a bounded brief,
and constructs the exact Claude CLI command. ``--dry-run`` is the default and
never starts a process; launching requires the explicit ``--launch`` flag and
a fresh tmux session name.

Guarantees:

- model, effort, and permission mode are pinned from the project registry;
  ``bypassPermissions`` and dangerous-skip flags are rejected outright;
- ``fallback = "stop"`` is enforced, not just documented: every command
  carries ``--settings '{"switchModelsOnFlag": false}'``;
- no ``--fallback-model``, ``--continue``, ``--resume``, or
  ``--dangerously-skip-permissions`` is ever emitted;
- task and profile inputs are read exactly once; parsing, secret scanning,
  hashing, the brief, and the Claude payload all use the same immutable text;
- launch identity is high-entropy and atomically reserved: the run directory
  is created with ``exist_ok=False`` and a ``pending`` manifest is persisted
  BEFORE tmux starts; success updates it to ``launched``, failure to
  ``failed``. The reservation is an owned :class:`state.ReservedRun` handle
  held open from before the pending write through the tmux attempt, the
  final status update, and cleanup: every manifest write goes through the
  same verified run-directory FD, so a directory swapped in at the run path
  after reservation can never receive a manifest (identity continuity — see
  ``state.py`` for the honest threat model). There is no path-based manifest
  API to regress to;
- manifest-write failures are reported truthfully and identity-accurately:
  a pre-publish failure leaves the previously published record
  authoritative on the reservation-bound run-directory inode and says so,
  while a post-publish directory-sync failure
  (``state.StateCommitUncertain``) reports the new manifest as published to
  the **bound inode** ``(dev, ino)`` with durability unconfirmed, states
  the real tmux state, and never claims the pending record still stands.
  No uncertainty message claims the reservation-time run path currently
  holds the manifest: a same-UID rename can move the bound directory (and a
  replacement can be planted at the old path), so paths in these messages
  are labelled display-only and identity comes from the held FD, never
  from re-reading the path;
- only the verified prompt flags ``--append-system-prompt`` /
  ``--system-prompt`` are used (no file variants). Since 0.3.0b1 the brief
  and task payloads never ride the tmux command line: the runner writes
  them as run-scoped mode-0600 payload files from its single scanned read,
  and the capture wrapper — after verifying each payload's sha256 against
  the recorded hash — substitutes the brief for the one
  :data:`BRIEF_PLACEHOLDER` token in the Claude argv and feeds the task to
  Claude on stdin (``-p`` with no inline prompt). This also repairs the
  verified `tmux: command too long` launch failure for large task/brief
  pairs;
- launch starts a NEW named tmux session only and fails if the name exists —
  it never adopts, resumes, or replaces an existing session;
- terminal evidence is captured, not inferred: Claude runs with
  ``--output-format stream-json --verbose`` under the shell-free capture
  wrapper (``capture.py``, executed by absolute path with this
  interpreter), which creates the run-scoped, mode-0600
  ``<run-dir>/stream.jsonl`` exclusively (never overwriting, adopting, or
  following an existing entry), pipes Claude's structured stdout —
  including the top-level terminal ``result`` event — into it
  byte-for-byte, and propagates Claude's exit status. The manifest's
  ``expected_transcript_path`` names that stream (what the watchdog and
  model audit consume); ``native_transcript_path`` separately preserves
  Claude's native session JSONL for diagnosis only. Dry runs describe both
  future paths but create no stream;
- user-facing output and the run manifest carry hashes, sizes, and paths —
  never the brief or task prompt contents (the capture argv is recorded
  with the same redaction). The task text appears on NO process command
  line; the brief is substituted into the Claude argv at exec time and
  remains visible to same-host process inspection of the Claude process,
  as do the run-scoped 0600 payload files to the same UID (see README).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from . import __version__, state
from .brief import BriefError, parse_task_text, render_brief
from .config import (
    ALLOWED_PERMISSION_MODES,
    ConfigError,
    format_budget_usd,
    load_profile,
    resolve_project,
)


class RunnerError(ValueError):
    """The runner cannot build or launch a safe, reproducible command."""


FORBIDDEN_FLAGS = (
    "--fallback-model",
    "--continue",
    "--resume",
    "--dangerously-skip-permissions",
)

# Enforces `fallback = "stop"` inside Claude itself: model switching is
# disabled for the launched session, so the pinned model either serves or the
# session stops — it never silently falls back.
NO_FALLBACK_SETTINGS = json.dumps({"switchModelsOnFlag": False})

# Substitution slot for the brief payload: the built Claude argv carries
# this token instead of the brief text; the capture wrapper replaces the
# single occurrence with the sha256-verified payload at exec time. Must
# match capture.BRIEF_PLACEHOLDER (pinned by a unit test; capture.py is
# import-free by design).
BRIEF_PLACEHOLDER = "@fable-session-brief-payload@"

# Run-scoped private payload file names (mode 0600, inside the run dir).
BRIEF_PAYLOAD_FILENAME = "brief.payload"
TASK_PAYLOAD_FILENAME = "task.payload"

# Full tmux session name allowlist: ':' and '.' are tmux target syntax
# (session:window.pane) and could address other sessions; whitespace and
# control characters could forge summary lines. Checked with fullmatch():
# unlike '$', which matches before one trailing newline, the whole name must
# satisfy the allowlist.
_TMUX_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

_RESERVE_ATTEMPTS = 3

# Renamed with the 0.2.0 fable-session release: deterministic dry-run
# session ids differ from 0.1.0 ones by design (a dry run creates no state
# worth preserving across the rename).
_SESSION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "fable-session")

PROG = "fable-session run"


def find_claude(explicit: Path | None = None, home: Path | None = None) -> Path:
    """Resolve the Claude binary: explicit path, then ~/.local/bin, then PATH.

    The resolved binary must be an executable regular file, returned as one
    lexically absolute path anchored in the caller's cwd: tmux later changes
    cwd to the project repo, so a relative path verified here could name a
    different file (or a PATH entry) at execution time.
    """
    if explicit is not None:
        explicit = Path(os.path.abspath(explicit))
        if not explicit.is_file():
            raise RunnerError(f"claude binary not found at --claude-bin {explicit}")
        if not os.access(explicit, os.X_OK):
            raise RunnerError(
                f"claude binary at --claude-bin {explicit} is not executable"
            )
        return explicit
    local = (home or Path.home()) / ".local" / "bin" / "claude"
    if local.is_file():
        if not os.access(local, os.X_OK):
            raise RunnerError(f"claude binary at {local} is not executable")
        return local
    which = shutil.which("claude")
    if which:
        # A relative PATH entry makes which() return a relative string.
        return Path(os.path.abspath(which))
    raise RunnerError("claude binary not found in ~/.local/bin or PATH")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def expected_transcript_path(repo: Path, session_id: str, home: Path | None = None) -> Path:
    """Native Claude Code JSONL transcript location for a repo-cwd session.

    Diagnosis-only: the native session JSONL never contains the top-level
    terminal ``result`` event, so it can never serve as watchdog/audit
    terminal evidence — that is :func:`stream_transcript_path`'s job.
    """
    munged = re.sub(r"[^A-Za-z0-9-]", "-", str(repo))
    return (home or Path.home()) / ".claude" / "projects" / munged / f"{session_id}.jsonl"


STREAM_FILENAME = "stream.jsonl"


def stream_transcript_path(run_id: str, state_dir: Path | None = None) -> Path:
    """Run-scoped structured stream file: the manifest's
    ``expected_transcript_path`` consumed by watchdog and model audit."""
    return state.runs_dir(state_dir) / run_id / STREAM_FILENAME


def capture_wrapper_path() -> Path:
    """Absolute path of the self-contained capture wrapper script.

    tmux executes it by path with the current interpreter, so the launch
    stays argv-based and needs no importable package in the tmux
    environment."""
    return Path(__file__).resolve().with_name("capture.py")


def payload_paths(run_id: str, state_dir: Path | None = None) -> tuple[Path, Path]:
    """Run-scoped private payload files (brief, task) for one run.

    Written 0600 at launch time from the single scanned read; a dry run
    only describes them and never creates them."""
    run_dir = state.runs_dir(state_dir) / run_id
    return run_dir / BRIEF_PAYLOAD_FILENAME, run_dir / TASK_PAYLOAD_FILENAME


def build_capture_command(
    stream_path: Path,
    claude_cmd: list[str],
    *,
    brief_payload: Path,
    brief_sha256: str,
    task_payload: Path,
    task_sha256: str,
) -> list[str]:
    """Wrap the exact Claude argv in the shell-free capture wrapper.

    The wrapper creates ``stream_path`` exclusively (0600, never overwrite
    or follow), hands it to Claude as stdout, and propagates Claude's exit
    status. It also delivers the prompt payloads: the brief payload is
    hash-verified and substituted for the single :data:`BRIEF_PLACEHOLDER`
    in the Claude argv, and the task payload is hash-verified and attached
    as Claude's stdin (``-p`` print mode reads the prompt from stdin). No
    shell, no pipeline, no redirection strings — and no prompt text on any
    tmux command line."""
    return [
        sys.executable,
        str(capture_wrapper_path()),
        "--dest",
        str(stream_path),
        "--brief-payload",
        str(brief_payload),
        "--brief-sha256",
        brief_sha256,
        "--task-payload",
        str(task_payload),
        "--task-sha256",
        task_sha256,
        "--",
        *claude_cmd,
    ]


def build_command(
    claude_bin: Path,
    model: str,
    effort: str,
    permission_mode: str,
    brief_mode: str,
    session_id: str,
    max_budget_usd: str | None = None,
) -> list[str]:
    """Build the pinned Claude command — payload-free by construction.

    Model, effort, and permission mode are explicit; no-fallback settings are
    always attached; fallback/resume/permission-bypass flags are never added.
    ``max_budget_usd`` is the already-canonical decimal string from
    :func:`config.format_budget_usd`; when set, exactly one
    ``--max-budget-usd`` argument is emitted, and when ``None`` no budget
    flag appears at all.

    Prompt payloads never appear here: the brief slot carries only
    :data:`BRIEF_PLACEHOLDER` (substituted by the capture wrapper from the
    hash-verified run-scoped payload file at exec time), and ``-p`` is
    emitted with no inline prompt — the task arrives on Claude's stdin from
    its own verified payload file. The command therefore stays short and
    payload-free regardless of task/brief size (the 0.3.0b1 `command too
    long` repair).
    """
    if permission_mode not in ALLOWED_PERMISSION_MODES:
        raise RunnerError(
            f"permission mode '{permission_mode}' not in allowed set "
            f"{ALLOWED_PERMISSION_MODES}; bypass modes are never emitted"
        )
    prompt_flag = "--append-system-prompt" if brief_mode == "append" else "--system-prompt"
    cmd = [
        str(claude_bin),
        "--model",
        model,
        "--effort",
        effort,
        "--permission-mode",
        permission_mode,
        "--session-id",
        session_id,
        "--settings",
        NO_FALLBACK_SETTINGS,
        *(
            ["--max-budget-usd", max_budget_usd]
            if max_budget_usd is not None
            else []
        ),
        # Structured stdout is the lane's terminal evidence: the stream
        # carries Claude's top-level `result` event, which the watchdog and
        # model audit require and the native session JSONL never contains.
        # `-p` with stream-json requires --verbose. No partial-message
        # streaming: events land whole, one JSON object per line.
        "--output-format",
        "stream-json",
        "--verbose",
        prompt_flag,
        BRIEF_PLACEHOLDER,
        # Print mode with NO inline prompt: the task payload arrives on
        # stdin, so the task text appears on no process command line.
        "-p",
    ]
    forbidden = [flag for flag in FORBIDDEN_FLAGS if flag in cmd]
    if forbidden:
        raise RunnerError(f"forbidden flags in command: {forbidden}")
    return cmd


def redact_command(cmd: list[str], brief: str, task_text: str) -> list[str]:
    """Replace prompt payloads with hash/size placeholders for logs/manifest.

    The built command carries only :data:`BRIEF_PLACEHOLDER` in the brief
    slot; it is rendered as the brief's hash/size token so logs and
    manifests describe the effective command without any prompt text. The
    literal brief/task branches remain as defense in depth — no built
    command contains those payloads anymore."""
    redacted = []
    for arg in cmd:
        if arg == BRIEF_PLACEHOLDER or arg == brief:
            redacted.append(
                f"<brief sha256={sha256_text(brief)[:12]} "
                f"bytes={len(brief.encode('utf-8'))}>"
            )
        elif arg == task_text:
            redacted.append(
                f"<task sha256={sha256_text(task_text)[:12]} "
                f"bytes={len(task_text.encode('utf-8'))}>"
            )
        else:
            redacted.append(arg)
    return redacted


def git_branch(repo: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "unknown"


def _parse_args(argv: list[str] | None, prog: str = PROG) -> argparse.Namespace:
    description = (
        "Build (and explicitly launch) a pinned, bounded Claude Code session."
    )
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--project", required=True, help="project name from the registry")
    parser.add_argument("--task", required=True, help="absolute path to the task markdown file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="build and show the command without launching (default behavior)",
    )
    parser.add_argument(
        "--launch",
        action="store_true",
        help="actually start a new tmux session running Claude (requires --tmux)",
    )
    parser.add_argument("--tmux", help="new tmux session name (must start with the project prefix)")
    parser.add_argument("--registry", type=Path, help="override host registry path (tests/fixtures)")
    parser.add_argument("--state-dir", type=Path, help="override state directory (tests/fixtures)")
    parser.add_argument("--claude-bin", type=Path, help="override claude binary path (tests/fixtures)")
    return parser.parse_args(argv)


def _tmux_session_exists(name: str) -> bool:
    # '=' forces exact-name matching; without it tmux prefix-matches and 'yb'
    # would collide with 'yb2'.
    try:
        proc = subprocess.run(
            ["tmux", "has-session", "-t", f"={name}"],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        # tmux vanished between the which() preflight and this call.
        raise RunnerError(f"cannot run tmux has-session: {exc}") from exc
    return proc.returncode == 0


def _tmux_preflight(name: str) -> None:
    """Read-only checks before any state is reserved or tmux is started."""
    try:
        tmux_path = shutil.which("tmux")
    except OSError as exc:
        # PATH discovery itself failed (e.g. an unreadable PATH entry);
        # handled like any other refusal, never a traceback.
        raise RunnerError(f"cannot locate tmux on PATH: {exc}") from exc
    if tmux_path is None:
        raise RunnerError("tmux not found in PATH")
    if _tmux_session_exists(name):
        raise RunnerError(
            f"tmux session '{name}' already exists; this tool only starts new "
            "sessions and never adopts or replaces existing ones"
        )


def _tmux_new_session(name: str, repo: Path, cmd: list[str]) -> None:
    # tmux itself refuses duplicate -s names, so the preflight check has no
    # exploitable race: a name taken in between still fails here.
    try:
        proc = subprocess.run(
            ["tmux", "new-session", "-d", "-s", name, "-c", str(repo), "--", *cmd],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        # tmux vanished after preflight; the caller records the run as
        # 'failed' exactly as for a nonzero exit.
        raise RunnerError(f"cannot run tmux new-session: {exc}") from exc
    if proc.returncode != 0:
        raise RunnerError(f"tmux new-session failed: {proc.stderr.strip()}")


def _reserve_launch_run(project_name: str, stamp: datetime.datetime,
                        state_dir: Path | None) -> state.ReservedRun:
    """Atomically reserve a high-entropy launch run; retry on collision.

    Returns the owned reservation handle: the caller must keep it open
    through every manifest write and close it on all paths."""
    for _ in range(_RESERVE_ATTEMPTS):
        run_id = (
            f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-{project_name}-"
            f"{uuid.uuid4().hex[:12]}"
        )
        try:
            return state.reserve_run(run_id, state_dir=state_dir)
        except state.RunCollisionError:
            continue
    raise RunnerError(
        f"could not reserve a unique run directory after {_RESERVE_ATTEMPTS} "
        "attempts; the state directory may be corrupted"
    )


def _record_failure_status(reservation: state.ReservedRun, manifest: dict,
                           status: str, cause: RunnerError) -> None:
    """Record ``status`` through the SAME held reservation after the launch
    attempt itself failed with ``cause``.

    An ordinary (pre-publish) :class:`state.StateError` stays best-effort:
    nothing was published, the already persisted ``pending`` manifest
    remains the authoritative record, and the original launch error is what
    the user sees — swallowing keeps the message truthful. A
    :class:`state.StateCommitUncertain` is never swallowed: the ``status``
    manifest is already atomically visible in the reservation-bound
    run-directory inode and pending is no longer the record, so the raised
    error reports the original failure AND the
    published-but-durability-unconfirmed update (bound identity included,
    reservation-time path labelled display-only), preserving the original
    failure as the cause."""
    try:
        reservation.write_manifest({**manifest, "status": status})
    except state.StateCommitUncertain as exc:
        raise RunnerError(
            f"{cause}; additionally the '{status}' manifest was atomically "
            f"published to the bound run-directory inode, but its directory "
            f"sync failed, so the status update's durability across a crash "
            f"or power loss is unconfirmed ({exc})"
        ) from cause
    except state.StateError:
        pass


def run(argv: list[str] | None = None, out=None, prog: str = PROG) -> int:
    out = out or sys.stdout
    args = _parse_args(argv, prog)

    if args.state_dir is not None:
        # One lexical absolutization at the CLI boundary: state preparation,
        # the manifest's expected_transcript_path, and the capture --dest all
        # see the same absolute state root (capture refuses a relative
        # --dest, and tmux changes cwd before it runs). Not resolve():
        # symlink components must stay visible to the state layer's
        # component-wise O_NOFOLLOW checks.
        args.state_dir = Path(os.path.abspath(args.state_dir))

    if args.launch and args.dry_run:
        raise RunnerError("--launch and --dry-run are mutually exclusive")
    mode = "launch" if args.launch else "dry-run"
    if args.launch and not args.tmux:
        raise RunnerError("--launch requires --tmux <new-session-name>")
    if args.tmux and not args.launch:
        raise RunnerError("--tmux is only valid with --launch; dry runs start nothing")

    task_path = Path(args.task)
    if not task_path.is_absolute():
        raise RunnerError(f"task path must be absolute, got '{args.task}'")

    project = resolve_project(args.project, registry_path=args.registry)
    profile = load_profile(project)

    if args.launch:
        if not _TMUX_NAME_RE.fullmatch(args.tmux):
            raise RunnerError(
                f"tmux session name {args.tmux!r} must exactly match "
                f"{_TMUX_NAME_RE.pattern}: ':' and '.' are tmux target "
                "syntax; whitespace, control characters, and names over 64 "
                "characters are rejected"
            )
        if not args.tmux.startswith(project.tmux_prefix):
            raise RunnerError(
                f"tmux session name '{args.tmux}' must start with the project "
                f"prefix '{project.tmux_prefix}'"
            )

    # Read the task exactly once. Parsing, secret scanning, hashing, the
    # brief, and the Claude payload all use this same immutable text; a
    # second read could pick up unscanned bytes (TOCTOU).
    try:
        task_text = task_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RunnerError(f"task file not found: {task_path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise RunnerError(f"cannot read task file {task_path}: {exc}") from exc
    task = parse_task_text(task_text, task_path)

    brief = render_brief(project, profile, task)
    claude_bin = find_claude(args.claude_bin)

    profile_sha = profile.source_sha256  # hashed from the single profile read
    task_sha = sha256_text(task_text)
    brief_sha = sha256_text(brief)

    if args.launch:
        stamp = datetime.datetime.now(datetime.timezone.utc)
        start_time = stamp.isoformat(timespec="seconds")
        # The run id is reserved after the summary is printed (so the
        # operator always sees actor/model evidence, even on refusal); it
        # comes from the owned reservation handle below.
        # Session identity is independent of the run id and equally unique.
        session_id = str(uuid.uuid4())
        status = "pending"
    else:
        # Deterministic id/session: identical inputs give identical dry runs.
        # This namespace never collides with launch ids, which start with a
        # UTC timestamp and carry a random token.
        run_id = f"dryrun-{project.name}-{task_sha[:12]}-{profile_sha[:12]}"
        start_time = None
        session_id = str(
            uuid.uuid5(_SESSION_NAMESPACE, f"{run_id}:{task_sha}:{profile_sha}")
        )
        status = "dry-run"

    # Canonical budget argument (or None): validated at registry parse
    # time, re-derived deterministically here before command construction.
    budget_arg = (
        format_budget_usd(project.max_budget_usd)
        if project.max_budget_usd is not None
        else None
    )

    cmd = build_command(
        claude_bin, project.model, project.effort, project.permission_mode,
        profile.context_mode, session_id,
        max_budget_usd=budget_arg,
    )
    redacted = redact_command(cmd, brief, task_text)
    branch = git_branch(project.repo)
    native_transcript = expected_transcript_path(project.repo, session_id)
    brief_bytes = len(brief.encode("utf-8"))

    # Print the pre-launch summary before any state reservation or tmux
    # action so the operator sees actor/model/repo evidence even if the
    # launch itself is refused or fails.
    print(f"{prog} summary", file=out)
    print(f"  mode: {mode}", file=out)
    print(f"  actor: Claude Code, model {project.model} (effort {project.effort}, "
          f"fallback {project.fallback})", file=out)
    print(f"  permission mode: {project.permission_mode} "
          "(pinned via --permission-mode)", file=out)
    print(f"  fallback enforcement: --settings {NO_FALLBACK_SETTINGS}", file=out)
    if budget_arg is not None:
        print(f"  max budget: {budget_arg} USD "
              f"(enforced via --max-budget-usd {budget_arg})", file=out)
    else:
        print("  max budget: none configured (no budget flag emitted)",
              file=out)
    print(f"  host: {platform.node()}", file=out)
    print(f"  project: {project.name}", file=out)
    print(f"  repo: {project.repo} (branch {branch})", file=out)
    print(f"  task: {task_path} (sha256 {task_sha[:12]})", file=out)
    print(f"  profile: {project.profile_relpath} (sha256 {profile_sha[:12]})", file=out)
    print(f"  brief mode: {profile.context_mode} "
          f"({brief_bytes} bytes, sha256 {brief_sha[:12]})", file=out)
    print(f"  session id: {session_id}", file=out)
    print(f"  native transcript (diagnosis only): {native_transcript}", file=out)
    print(f"  launch command (redacted): {' '.join(redacted)}", file=out)

    def build_manifest(run_id: str) -> dict:
        # The watchdog/audit transcript is the run-scoped structured stream
        # the capture wrapper will create; Claude's native session JSONL is
        # kept as a separate, clearly named diagnosis path. The capture
        # argv is recorded with the same hash/size redaction as the Claude
        # command — never prompt contents. Payload paths are descriptive:
        # a launch writes them before tmux, a dry run creates nothing.
        stream = stream_transcript_path(run_id, args.state_dir)
        brief_payload, task_payload = payload_paths(run_id, args.state_dir)
        capture_cmd = build_capture_command(
            stream, cmd,
            brief_payload=brief_payload, brief_sha256=brief_sha,
            task_payload=task_payload, task_sha256=task_sha,
        )
        return {
            "tool": f"fable-session {__version__}",
            "run_id": run_id,
            "mode": mode,
            "status": status,
            "project": project.name,
            "repo": str(project.repo),
            "branch": branch,
            "model": project.model,
            "effort": project.effort,
            "fallback": project.fallback,
            "permission_mode": project.permission_mode,
            "no_fallback_settings": NO_FALLBACK_SETTINGS,
            # Structural metadata only: the validated TOML number (or a
            # truthful null when no budget is configured).
            "max_budget_usd": project.max_budget_usd,
            "brief_mode": profile.context_mode,
            "brief_sha256": brief_sha,
            "brief_bytes": brief_bytes,
            "task_path": str(task_path),
            "task_sha256": task_sha,
            "profile_path": project.profile_relpath,
            "profile_sha256": profile_sha,
            "claude_bin": str(claude_bin),
            "session_id": session_id,
            "expected_transcript_path": str(stream),
            "native_transcript_path": str(native_transcript),
            # Run-scoped private payload files (paths + hashes only; a dry
            # run describes them without creating them).
            "brief_payload_path": str(brief_payload),
            "task_payload_path": str(task_payload),
            # Truthful payload REALITY, not intent: False until BOTH
            # run-scoped 0600 payload files were actually created for a
            # launch; every dry-run manifest stays False (paths above are
            # descriptive only). Flipped by the launch path after its
            # payload writes succeed; absent from pre-0.3.0b1 manifests,
            # which stay fully readable (nothing keys off it).
            "payload_files_created": False,
            "tmux_session": args.tmux if args.launch else None,
            "command_redacted": redacted,
            "capture_command_redacted": redact_command(
                capture_cmd, brief, task_text
            ),
            "start_time": start_time,
        }

    if not args.launch:
        manifest = build_manifest(run_id)
        print(f"  run id: {run_id}", file=out)
        print(f"  structured stream (future): "
              f"{manifest['expected_transcript_path']}", file=out)
        # Open-or-create is dry-run-only by contract (disjoint 'dryrun-'
        # namespace); the write still goes through the one held FD of this
        # bounded reservation lifetime.
        with state.open_dry_run(run_id, state_dir=args.state_dir) as reservation:
            try:
                manifest_path = reservation.write_manifest(manifest)
            except state.StateCommitUncertain as exc:
                raise RunnerError(
                    "dry run launched nothing; its manifest was atomically "
                    f"published to the bound run-directory inode, but its "
                    f"durability is unconfirmed ({exc})"
                ) from exc
        print(f"  run manifest: {manifest_path}", file=out)
        print("  dry run: nothing was launched. Use --launch --tmux "
              f"{project.tmux_prefix}<name> to start a new session.", file=out)
        return 0

    # Read-only preflight: refuse (before reserving any state) if tmux is
    # missing or the session name is taken. Then atomically reserve the run
    # identity; any failure here prevents the tmux launch entirely. The
    # reservation handle stays open from before the pending write through
    # the tmux attempt, the final status update, and cleanup: every manifest
    # write below uses its one verified run-directory FD, and any exception
    # closes it.
    _tmux_preflight(args.tmux)
    with _reserve_launch_run(project.name, stamp, args.state_dir) as reservation:
        run_id = reservation.run_id
        manifest = build_manifest(run_id)
        # The tmux session runs the capture wrapper (argv only, no shell):
        # it creates the private stream exclusively, verifies and delivers
        # the prompt payloads (brief via placeholder substitution, task via
        # stdin), and pipes Claude's structured stdout — terminal `result`
        # included — into the stream. The tmux command line itself never
        # carries prompt text.
        brief_payload, task_payload = payload_paths(run_id, args.state_dir)
        capture_cmd = build_capture_command(
            stream_transcript_path(run_id, args.state_dir), cmd,
            brief_payload=brief_payload, brief_sha256=brief_sha,
            task_payload=task_payload, task_sha256=task_sha,
        )
        print(f"  run id: {run_id}", file=out)
        print(f"  structured stream: "
              f"{manifest['expected_transcript_path']}", file=out)
        # Persist the pending record BEFORE tmux: if this write fails,
        # nothing starts. The pending manifest already identifies actor,
        # model, session id, and tmux name, so an interrupted launch is
        # never anonymous.
        try:
            manifest_path = reservation.write_manifest(manifest)
        except state.StateCommitUncertain as exc:
            # The pending manifest IS visible in the bound run-directory
            # inode; only its durability is unconfirmed. Fail closed (no
            # tmux) without claiming the write left nothing behind.
            raise RunnerError(
                "no tmux session was started: the pending manifest was "
                f"atomically published to the bound run-directory inode, "
                f"but its durability is unconfirmed ({exc}); refusing to "
                "launch"
            ) from exc
        print(f"  run manifest: {manifest_path} (pending)", file=out)
        # Write the run-scoped 0600 payload files from the SAME once-read
        # text that was scanned and hashed (read-once contract), BEFORE
        # tmux: a lane never starts without its verified payloads in place.
        try:
            reservation.write_private_file(
                BRIEF_PAYLOAD_FILENAME, brief.encode("utf-8")
            )
            reservation.write_private_file(
                TASK_PAYLOAD_FILENAME, task_text.encode("utf-8")
            )
        except state.StateError as exc:
            failure = RunnerError(
                "no tmux session was started: cannot write the run-scoped "
                f"prompt payload files ({exc})"
            )
            _record_failure_status(reservation, manifest, "failed", failure)
            raise failure from exc
        # BOTH payload files now really exist: every manifest write from
        # here on records that truthfully. A partial or failed payload
        # write above never reaches this line, so its 'failed' record
        # keeps payload_files_created false.
        manifest = {**manifest, "payload_files_created": True}
        try:
            _tmux_new_session(args.tmux, project.repo, capture_cmd)
        except RunnerError as exc:
            # tmux did not start. The helper raises a combined error itself
            # when the 'failed' status was published but not durably synced;
            # otherwise the original tmux failure propagates unchanged.
            _record_failure_status(reservation, manifest, "failed", exc)
            raise
        try:
            reservation.write_manifest({**manifest, "status": "launched"})
        except state.StateCommitUncertain as exc:
            # The launched manifest IS the visible record on the bound
            # inode now; claiming the pending record still identifies the
            # session would be false — as would pointing at the
            # reservation-time path, which a rename may have made stale.
            raise RunnerError(
                f"tmux session '{args.tmux}' is running and the launched "
                f"manifest was atomically published to the bound "
                f"run-directory inode, but its durability across a crash "
                f"or power loss is unconfirmed ({exc})"
            ) from exc
        except state.StateError as exc:
            dev, ino = reservation.identity()
            raise RunnerError(
                f"tmux session '{args.tmux}' was launched, but updating the "
                f"run manifest failed before anything was published ({exc}); "
                f"the pending record still identifying this session lives "
                f"on the bound run-directory inode (dev={dev}, ino={ino}) "
                f"if that directory still exists; its reservation-time "
                f"display path {manifest_path} may be stale after a rename "
                f"or replacement"
            ) from exc
    print(f"  launched: new tmux session '{args.tmux}' in {project.repo}", file=out)
    return 0


def main(argv: list[str] | None = None, prog: str = PROG) -> int:
    try:
        return run(argv, prog=prog)
    except (ConfigError, BriefError, RunnerError, state.StateError) as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
