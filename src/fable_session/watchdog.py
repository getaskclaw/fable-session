"""``fable-session watch``: exact-lane JSONL lifecycle monitor (Task 7).

Monitors exactly ONE runner-created lane, identified by the absolute path of
its ``fable-session run`` manifest. It never scans other projects, tmux
panes, PIDs, home directories, or hosts, and it never acts on the session —
no keys, no retries, no model switches, no kills, no file changes. It reads,
classifies, and reports.

Inputs (fail closed with exit 2 on anything else):

- ``--manifest`` must be an absolute, existing, regular, non-symlinked file
  containing the runner manifest JSON; the lane identity is its
  ``session_id`` (required), ``run_id`` and ``tmux_session`` (optional).
- The transcript is the manifest's ``expected_transcript_path`` and must
  pass the same absolute/regular/non-symlink checks — re-verified on every
  scan, so a file swapped for a symlink mid-run fails closed.
- Any transcript session id differing from the manifest's is a lane
  mismatch: separate sessions can never collide or share dedupe state.

Events: evidence rules are shared with the model audit via
:func:`jsonl.scan_lifecycle` — only STRUCTURED entries are events; quoted
warning text inside assistant/user content never is. One compact JSON object
per newly confirmed event on stdout; total silence otherwise:

- ``refusal_pause``      structured system refusal/pause event
- ``model_fallback``     structured system fallback event
- ``permission_block``   structured system permission-block event
- ``malformed_evidence`` lifecycle-relevant integrity failure, no result yet
- ``completed``          exactly one successful terminal result (terminal)
- ``completed_error``    exactly one unsuccessful/ambiguous-fields result
                         (terminal)
- ``completed_ambiguous`` multiple terminal results, or a terminal result on
                         tainted (malformed) evidence (terminal)
- ``interrupted``        ``--follow`` only: the lane's exact tmux session is
                         gone AND the transcript stayed byte-stable through
                         the settle window AND no terminal result exists
                         (terminal)

An unterminated final JSONL line is an in-progress write: tolerated until it
completes, never malformed evidence, never a premature verdict.

Dedupe state: persisted per lane (default ``watchdog.state.json`` next to
the manifest, override with ``--state-file``), keyed by session id plus
event identity (kind + per-kind ordinal / terminal marker). Writes are
atomic (exclusive ``O_NOFOLLOW`` temp + fsync + ``os.replace``) and contain
only the schema version, lane identity, and emitted event keys — never
prompts, tool payloads, credentials, or transcript content. A state file
belonging to a different session fails closed. The repo's documented
same-UID limitation applies here too: another same-UID process can replace
the state file; this tool does not defend against its own user.

Modes:

- ``--once``    one scan, emit any new events, return.
- ``--follow``  poll ONLY this manifest's transcript every
                ``--poll-interval`` seconds (default 2.0) and exit by itself
                at the lane's terminal event. Interruption is proved only
                from the manifest's exact tmux session name (exact-match
                ``tmux has-session -t =NAME``); with no ``tmux_session`` in
                the manifest, interruption detection is disabled and only a
                terminal result ends the follow. A failed tmux probe proves
                nothing and never declares an interruption. The settle
                window (``--settle-seconds``, default 10.0) is measured over
                consecutive polls in which the session is gone and the
                transcript is byte-stable.

Exit codes (stable contract):

- 0  clean: ``--once`` scan completed with the lane in progress or
     successfully completed; ``--follow`` exited on the successful terminal
     result. A missing terminal result is never called complete — it is
     simply "in progress" (or, in ``--follow``, eventually ``interrupted``).
- 1  the lane reached a confirmed non-success terminal state:
     ``completed_error``, ``completed_ambiguous``, or ``interrupted``.
- 2  usage, input-validation, or state error (bad flags; missing, relative,
     malformed, non-regular, or symlinked manifest/transcript/state inputs;
     lane/session mismatch; state write failure). Nothing was concluded
     about the lane.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import jsonl
from .model_audit import ModelAuditError, _validated_input_file
from .runner import _TMUX_NAME_RE

SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_LANE_FAILED = 1
EXIT_ERROR = 2

DEFAULT_POLL_INTERVAL = 2.0
DEFAULT_SETTLE_SECONDS = 10.0

STATE_FILENAME = "watchdog.state.json"

PROG = "fable-session watch"
LEGACY_PROG = "claude-session-watchdog"

EVENT_COMPLETED = "completed"
EVENT_COMPLETED_ERROR = "completed_error"
EVENT_COMPLETED_AMBIGUOUS = "completed_ambiguous"
EVENT_INTERRUPTED = "interrupted"
EVENT_MALFORMED = "malformed_evidence"

_TERMINAL_EXIT_CODES = {
    EVENT_COMPLETED: EXIT_OK,
    EVENT_COMPLETED_ERROR: EXIT_LANE_FAILED,
    EVENT_COMPLETED_AMBIGUOUS: EXIT_LANE_FAILED,
    EVENT_INTERRUPTED: EXIT_LANE_FAILED,
}


class WatchdogError(ValueError):
    """The watchdog cannot run on safe, validated inputs."""


@dataclass(frozen=True)
class Lane:
    """The one lane this process monitors, resolved from its manifest."""

    manifest_path: Path
    transcript_path: Path
    session_id: str
    run_id: str | None
    tmux_session: str | None


def _checked_file(raw: str, label: str) -> Path:
    """Absolute + existing + regular + non-symlink, reusing the audit's
    exact input semantics (one truth model for safe input files)."""
    try:
        return _validated_input_file(raw, label)
    except ModelAuditError as exc:
        raise WatchdogError(str(exc)) from exc


def load_lane(manifest_raw: str) -> Lane:
    """Resolve the exact lane identity from one runner manifest path."""
    manifest_path = _checked_file(manifest_raw, "manifest")
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WatchdogError(f"cannot read manifest {manifest_path}: {exc}") from exc
    try:
        manifest = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise WatchdogError(
            f"manifest {manifest_path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(manifest, dict):
        raise WatchdogError(f"manifest {manifest_path} is not a JSON object")

    session_id = manifest.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise WatchdogError(
            f"manifest {manifest_path} has no non-empty string 'session_id'"
        )
    transcript_raw = manifest.get("expected_transcript_path")
    if not isinstance(transcript_raw, str) or not transcript_raw:
        raise WatchdogError(
            f"manifest {manifest_path} has no non-empty string "
            "'expected_transcript_path'"
        )
    transcript_path = _checked_file(transcript_raw, "manifest transcript")

    run_id = manifest.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or not run_id):
        raise WatchdogError(
            f"manifest {manifest_path} 'run_id' must be a non-empty string when present"
        )
    tmux_session = manifest.get("tmux_session")
    if tmux_session is not None and (
        not isinstance(tmux_session, str) or not _TMUX_NAME_RE.fullmatch(tmux_session)
    ):
        # The name is later used as an exact tmux target; anything outside
        # the runner's launch allowlist is refused rather than probed.
        raise WatchdogError(
            f"manifest {manifest_path} carries an unsafe 'tmux_session' name; "
            f"launch names must exactly match {_TMUX_NAME_RE.pattern}"
        )
    return Lane(manifest_path, transcript_path, session_id, run_id, tmux_session)


# --- dedupe state -----------------------------------------------------------


def _load_state(path: Path, lane: Lane) -> set[str]:
    """Load emitted-event keys for THIS lane; fail closed on anything odd."""
    if path.is_symlink():
        raise WatchdogError(
            f"state file {path} is a symlink; symlinks are not followed"
        )
    if not path.exists():
        return set()
    if not path.is_file():
        raise WatchdogError(f"state file {path} is not a regular file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise WatchdogError(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise WatchdogError(f"state file {path} has an unsupported format")
    if data.get("session_id") != lane.session_id:
        raise WatchdogError(
            f"state file {path} belongs to a different lane/session; "
            "dedupe state is never shared between sessions"
        )
    emitted = data.get("emitted")
    if not isinstance(emitted, list) or not all(
        isinstance(key, str) for key in emitted
    ):
        raise WatchdogError(f"state file {path} has an unsupported format")
    return set(emitted)


def _write_state(path: Path, lane: Lane, emitted: set[str]) -> None:
    """Atomically persist dedupe state: identity + event keys, nothing else."""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "session_id": lane.session_id,
        "run_id": lane.run_id,
        "emitted": sorted(emitted),
    }
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(
            tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
    except OSError as exc:
        raise WatchdogError(
            f"cannot create state temp file for {path}: {exc}"
        ) from exc
    try:
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("os.write made no progress")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except OSError as exc:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise WatchdogError(f"cannot write state file {path}: {exc}") from exc


# --- scanning and event computation ------------------------------------------


def _scan(lane: Lane) -> dict:
    # Re-validate the transcript on EVERY scan: a symlink or non-regular
    # file swapped in mid-run fails closed instead of being followed.
    _checked_file(str(lane.transcript_path), "transcript")
    try:
        return jsonl.scan_lifecycle(lane.transcript_path)
    except OSError as exc:
        raise WatchdogError(
            f"cannot read transcript {lane.transcript_path}: {exc}"
        ) from exc


def _check_session(lane: Lane, scan: dict) -> None:
    if any(sid != lane.session_id for sid in scan["session_ids"]):
        raise WatchdogError(
            f"transcript {lane.transcript_path} carries a session id that "
            "does not match the manifest lane; refusing to monitor a "
            "mismatched lane"
        )


def _lane_events(lane: Lane, scan: dict) -> tuple[list[tuple[str, dict]], str | None]:
    """Map one lifecycle scan to (dedupe key, payload) pairs + terminal kind.

    Keys are ``<session_id>|<event>|<identity>``: append-only transcripts
    make per-kind ordinals stable, and the session prefix keeps separate
    sessions from ever colliding in shared state.
    """
    events: list[tuple[str, dict]] = []
    for ev in scan["events"]:
        key = f"{lane.session_id}|{ev['kind']}|{ev['ordinal']}"
        payload = {
            "event": ev["kind"],
            "ordinal": ev["ordinal"],
            "subtype": ev["subtype"],
        }
        if ev["model"]:
            payload["model"] = ev["model"]
        events.append((key, payload))

    reasons = scan["integrity_reasons"]
    terminal: tuple[str, dict] | None = None
    if scan["result_count"] > 1:
        # Ambiguous completion (e.g. concatenated runs): reported truthfully,
        # never silently resolved to one of the results.
        codes = sorted(set(reasons) | {jsonl.REASON_MULTIPLE_TERMINAL_RESULTS})
        terminal = (
            EVENT_COMPLETED_AMBIGUOUS,
            {"event": EVENT_COMPLETED_AMBIGUOUS, "reason_codes": codes},
        )
    elif scan["result_count"] == 1 and reasons:
        # Same precedence rule as the audit: integrity failures win over a
        # tempting completion verdict.
        terminal = (
            EVENT_COMPLETED_AMBIGUOUS,
            {"event": EVENT_COMPLETED_AMBIGUOUS, "reason_codes": reasons},
        )
    elif scan["result_count"] == 1:
        meta = scan["result"]
        if meta["subtype"] == "success" and meta["is_error"] is False:
            terminal = (EVENT_COMPLETED, {"event": EVENT_COMPLETED, **meta})
        else:
            terminal = (EVENT_COMPLETED_ERROR, {"event": EVENT_COMPLETED_ERROR, **meta})
    elif reasons:
        # Malformed evidence with no terminal result yet: a diagnostic, not
        # a terminal state — the stream may still be running. Keyed by the
        # reason set, so a growing set emits a fuller event once.
        key = f"{lane.session_id}|{EVENT_MALFORMED}|{','.join(reasons)}"
        events.append((key, {"event": EVENT_MALFORMED, "reason_codes": reasons}))

    if terminal is not None:
        kind, payload = terminal
        events.append((f"{lane.session_id}|{kind}|terminal", payload))
        return events, kind
    return events, None


def _emit_new(
    lane: Lane,
    events: list[tuple[str, dict]],
    emitted: set[str],
    out,
    state_path: Path,
) -> None:
    """Print each not-yet-emitted event as one compact JSON line, then
    persist the dedupe state. Nothing new -> empty stdout, no state write."""
    fresh = [(key, payload) for key, payload in events if key not in emitted]
    for _, payload in fresh:
        record = {
            "schema_version": SCHEMA_VERSION,
            "session_id": lane.session_id,
            "run_id": lane.run_id,
            **payload,
        }
        print(json.dumps(record, separators=(",", ":"), sort_keys=True),
              file=out, flush=True)
    if fresh:
        emitted.update(key for key, _ in fresh)
        _write_state(state_path, lane, emitted)


def _scan_once(lane: Lane, emitted: set[str], out, state_path: Path) -> str | None:
    scan = _scan(lane)
    _check_session(lane, scan)
    events, terminal = _lane_events(lane, scan)
    _emit_new(lane, events, emitted, out, state_path)
    return terminal


# --- follow mode --------------------------------------------------------------


def _tmux_session_alive(name: str) -> bool | None:
    """Exact-name probe for THIS lane's tmux session only — never a scan.

    '=' forces exact-name matching (never a prefix match on another lane).
    Returns True/False from tmux, or None when the probe itself failed:
    a failed probe proves nothing and never supports an interruption claim.
    """
    try:
        proc = subprocess.run(
            ["tmux", "has-session", "-t", f"={name}"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    return proc.returncode == 0


def _transcript_snapshot(path: Path) -> tuple[int, int]:
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise WatchdogError(f"cannot stat transcript {path}: {exc}") from exc
    return (st.st_size, st.st_mtime_ns)


def _follow(
    lane: Lane,
    emitted: set[str],
    out,
    state_path: Path,
    poll_interval: float,
    settle_seconds: float,
    sleep,
    monotonic,
    tmux_alive,
) -> int:
    """Poll only this lane's transcript; exit at its terminal event.

    Interruption requires ALL of: the manifest names a tmux session, an
    exact-name probe says it is gone, the transcript stayed byte-stable
    across consecutive polls for at least the settle window, and no terminal
    result exists. Then exactly one ``interrupted`` event is emitted.
    """
    quiet_since: float | None = None
    last_snapshot: tuple[int, int] | None = None
    while True:
        terminal = _scan_once(lane, emitted, out, state_path)
        if terminal is not None:
            return _TERMINAL_EXIT_CODES[terminal]
        snapshot = _transcript_snapshot(lane.transcript_path)
        gone = (
            lane.tmux_session is not None
            and tmux_alive(lane.tmux_session) is False
        )
        if gone and last_snapshot is not None and snapshot == last_snapshot:
            if quiet_since is None:
                quiet_since = monotonic()
            elif monotonic() - quiet_since >= settle_seconds:
                interrupted = [
                    (
                        f"{lane.session_id}|{EVENT_INTERRUPTED}|terminal",
                        {
                            "event": EVENT_INTERRUPTED,
                            "settle_seconds": settle_seconds,
                            "tmux_session": lane.tmux_session,
                        },
                    )
                ]
                _emit_new(lane, interrupted, emitted, out, state_path)
                return _TERMINAL_EXIT_CODES[EVENT_INTERRUPTED]
        else:
            quiet_since = None
        last_snapshot = snapshot
        sleep(poll_interval)


# --- CLI -----------------------------------------------------------------------


def _parse_args(argv: list[str] | None, prog: str = PROG) -> argparse.Namespace:
    description = (
        "Monitor exactly ONE runner lane's JSONL transcript and emit one "
        "compact JSON object per newly confirmed structured lifecycle "
        "event (silent otherwise). Exit codes: 0 clean/successful "
        "completion, 1 confirmed unsuccessful/ambiguous/interrupted "
        "terminal state, 2 usage or input error."
    )
    if prog == LEGACY_PROG:
        description += (
            " This command name is a deprecated compatibility alias of "
            "'fable-session watch', retained for one migration release."
        )
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument(
        "--manifest",
        required=True,
        help="absolute path to the run manifest.json (written by "
        "'fable-session run'; old claude-context-run 0.1.x manifests are "
        "accepted too) of the one lane to monitor",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--once", action="store_true", help="perform one scan and return"
    )
    mode.add_argument(
        "--follow",
        action="store_true",
        help="poll only this lane's transcript and exit at its terminal event",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=None,
        metavar="SEC",
        help=f"--follow poll interval in seconds (default {DEFAULT_POLL_INTERVAL})",
    )
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=None,
        metavar="SEC",
        help="--follow settle window before a gone lane with a byte-stable "
        f"transcript and no terminal result counts as interrupted "
        f"(default {DEFAULT_SETTLE_SECONDS})",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help="absolute path for this lane's dedupe state "
        f"(default: {STATE_FILENAME} next to the manifest)",
    )
    return parser.parse_args(argv)


def run(
    argv: list[str] | None = None,
    out=None,
    *,
    prog: str = PROG,
    sleep=time.sleep,
    monotonic=time.monotonic,
    tmux_alive=None,
) -> int:
    out = out or sys.stdout
    args = _parse_args(argv, prog)
    if args.once:
        for flag, value in (
            ("--poll-interval", args.poll_interval),
            ("--settle-seconds", args.settle_seconds),
        ):
            if value is not None:
                raise WatchdogError(f"{flag} is only valid with --follow")
    poll_interval = (
        args.poll_interval if args.poll_interval is not None else DEFAULT_POLL_INTERVAL
    )
    settle_seconds = (
        args.settle_seconds if args.settle_seconds is not None else DEFAULT_SETTLE_SECONDS
    )
    if poll_interval <= 0:
        raise WatchdogError("--poll-interval must be greater than 0 seconds")
    if settle_seconds < 0:
        raise WatchdogError("--settle-seconds must not be negative")

    lane = load_lane(args.manifest)
    if args.state_file is not None:
        state_path = Path(args.state_file)
        if not state_path.is_absolute():
            raise WatchdogError(
                f"state file path must be absolute, got '{args.state_file}'"
            )
    else:
        state_path = lane.manifest_path.parent / STATE_FILENAME
    emitted = _load_state(state_path, lane)

    if args.once:
        terminal = _scan_once(lane, emitted, out, state_path)
        return _TERMINAL_EXIT_CODES[terminal] if terminal is not None else EXIT_OK
    return _follow(
        lane,
        emitted,
        out,
        state_path,
        poll_interval,
        settle_seconds,
        sleep,
        monotonic,
        tmux_alive if tmux_alive is not None else _tmux_session_alive,
    )


def main(argv: list[str] | None = None, prog: str = PROG) -> int:
    try:
        return run(argv, prog=prog)
    except SystemExit as exc:  # argparse usage error (2) or --help (0)
        return int(exc.code or 0)
    except WatchdogError as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def legacy_main(argv: list[str] | None = None) -> int:
    """Deprecated ``claude-session-watchdog`` compatibility alias (one
    migration release only): identical flags and behavior under the old
    command name."""
    return main(argv, prog=LEGACY_PROG)


if __name__ == "__main__":
    sys.exit(main())
