"""Shell-free stdout capture and payload delivery for runner lanes.

``fable-session run`` starts this wrapper (by absolute file path, argv
only) inside the new tmux session:

    <python> capture.py --dest /abs/run-dir/stream.jsonl \
        [--brief-payload /abs/run-dir/brief.payload --brief-sha256 <hex>] \
        [--task-payload /abs/run-dir/task.payload --task-sha256 <hex>] \
        -- <claude argv...>

It creates the destination stream file exclusively (``O_CREAT | O_EXCL |
O_NOFOLLOW``, mode 0600 — the stream is private transcript data), executes
the exact Claude argv WITHOUT a shell, and hands the child that file
descriptor as stdout: the kernel writes Claude's structured
``--output-format stream-json`` output — including the top-level terminal
``result`` event the watchdog and model audit require — byte-for-byte into
the stream. The wrapper never reads, parses, alters, summarizes, retries,
or synthesizes stream events, and never mirrors the private stream to its
own stdout. Claude's stderr stays attached to the tmux pane.

Payload delivery (0.3.0b1 command-length/privacy repair): the brief and
task prompt texts travel in run-scoped, mode-0600 payload files written by
the runner from its single scanned read — never on the tmux command line,
which stays short and payload-free regardless of task size. The wrapper
opens each payload without following symlinks, requires a regular file,
verifies its sha256 against the hash the runner recorded, and only then
delivers it:

- the brief replaces the runner's placeholder token
  (:data:`BRIEF_PLACEHOLDER`), which must occur exactly once in the Claude
  argv when a brief payload is given — and never when one is not;
- the task payload becomes Claude's stdin (``-p`` print mode reads the
  prompt from stdin), so the task text appears on no process command line
  at all.

Fail-closed rules, all checked BEFORE the destination is created and
before Claude is invoked:

- a missing/relative/symlinked/non-regular payload, or one whose bytes do
  not match the recorded sha256, is a refusal (``EXIT_PAYLOAD``) that
  never echoes payload text;
- a payload flag without its hash, an unresolved or duplicated
  placeholder, a relative/malformed argv, or a relative ``--dest`` is a
  usage refusal (``EXIT_USAGE``);
- an existing destination (file, directory, or symlink — dangling or not)
  is never overwritten, adopted, or followed: exit ``EXIT_DEST``;
- a Claude binary that cannot be executed is reported as ``EXIT_SPAWN``;
- otherwise the wrapper exits with Claude's own exit status (a
  signal-killed child maps to the conventional ``128 + signal``).

This file is intentionally self-contained (stdlib only, no package
imports) so tmux can execute it by path in environments where the package
is not importable. The documented same-UID threat model applies: another
process of the same user can remove or replace the stream or payloads
after creation; the sha256 check narrows, but cannot close, that window.
This tool does not defend against its own user.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys

EXIT_USAGE = 2
EXIT_DEST = 3
EXIT_SPAWN = 4
EXIT_PAYLOAD = 5

# Must match runner.BRIEF_PLACEHOLDER exactly (this file stays import-free
# by design; the equality is pinned by a unit test).
BRIEF_PLACEHOLDER = "@fable-session-brief-payload@"

_USAGE = (
    "usage: capture.py --dest /abs/stream.jsonl "
    "[--brief-payload /abs/file --brief-sha256 <hex>] "
    "[--task-payload /abs/file --task-sha256 <hex>] -- <claude argv...>"
)


def _fail(code: int, message: str) -> int:
    print(f"fable-session-capture: error: {message}", file=sys.stderr)
    return code


def _parse(argv: list[str]) -> tuple[dict, list[str]] | None:
    """Parse the option block before ``--``; None on any malformed shape."""
    options = {}
    known = ("--dest", "--brief-payload", "--brief-sha256",
             "--task-payload", "--task-sha256")
    i = 0
    while i < len(argv):
        if argv[i] == "--":
            break
        if argv[i] not in known or argv[i] in options or i + 1 >= len(argv):
            return None
        options[argv[i]] = argv[i + 1]
        i += 2
    else:
        return None  # no `--` separator
    cmd = argv[i + 1:]
    if "--dest" not in options or not cmd:
        return None
    for flag, hash_flag in (("--brief-payload", "--brief-sha256"),
                            ("--task-payload", "--task-sha256")):
        if (flag in options) != (hash_flag in options):
            return None  # a payload always travels with its hash
    return options, cmd


class _PayloadError(Exception):
    """A payload failed verification; the message never carries its text."""


def _open_verified_payload(path: str, expected_sha256: str, label: str) -> int:
    """Open *path* without following symlinks, require a regular file,
    verify its full content hash, and return the FD positioned at 0."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise _PayloadError(
            f"cannot open {label} payload {path} ({exc}); symlinks are "
            "never followed"
        ) from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _PayloadError(
                f"{label} payload {path} is not a regular file"
            )
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            digest.update(chunk)
        if digest.hexdigest() != expected_sha256:
            raise _PayloadError(
                f"{label} payload {path} does not match its recorded "
                "sha256; refusing to deliver unverified prompt bytes"
            )
        os.lseek(fd, 0, os.SEEK_SET)
    except _PayloadError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise _PayloadError(
            f"cannot verify {label} payload {path}: {exc}"
        ) from exc
    return fd


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse(argv)
    if parsed is None:
        return _fail(EXIT_USAGE, _USAGE)
    options, cmd = parsed
    dest = options["--dest"]
    if not os.path.isabs(dest):
        return _fail(EXIT_USAGE, f"--dest must be absolute, got '{dest}'")
    for flag in ("--brief-payload", "--task-payload"):
        if flag in options and not os.path.isabs(options[flag]):
            return _fail(
                EXIT_USAGE, f"{flag} must be absolute, got '{options[flag]}'"
            )
    if not os.path.isabs(cmd[0]):
        # tmux runs this wrapper with cwd changed to the project repo, so a
        # relative argv[0] would resolve against that repo (or PATH) — not
        # against whatever the runner verified. Refused here, before the
        # destination is created and before anything can execute. Only
        # argv[0] is echoed: later argv words could carry private text.
        return _fail(
            EXIT_USAGE,
            f"command executable must be an absolute path, got '{cmd[0]}'",
        )

    # Placeholder discipline before any side effect: with a brief payload
    # the placeholder must occur exactly once (the substitution slot the
    # runner built); without one it must not occur at all — an unresolved
    # placeholder is never executed.
    placeholder_count = sum(1 for arg in cmd if arg == BRIEF_PLACEHOLDER)
    if "--brief-payload" in options:
        if placeholder_count != 1:
            return _fail(
                EXIT_USAGE,
                f"the brief placeholder must occur exactly once in the "
                f"command (found {placeholder_count})",
            )
    elif placeholder_count:
        return _fail(
            EXIT_USAGE,
            "the command carries a brief placeholder but no --brief-payload "
            "was given; refusing to execute an unresolved placeholder",
        )

    task_fd = -1
    try:
        # Verify every payload BEFORE the stream is created and before
        # Claude can run; a verification failure leaves no trace behind.
        if "--brief-payload" in options:
            brief_fd = _open_verified_payload(
                options["--brief-payload"], options["--brief-sha256"], "brief"
            )
            try:
                brief_bytes = b""
                while True:
                    chunk = os.read(brief_fd, 65536)
                    if not chunk:
                        break
                    brief_bytes += chunk
            finally:
                os.close(brief_fd)
            try:
                brief_text = brief_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return _fail(
                    EXIT_PAYLOAD, "brief payload is not valid UTF-8"
                )
            cmd = [brief_text if arg == BRIEF_PLACEHOLDER else arg
                   for arg in cmd]
        if "--task-payload" in options:
            task_fd = _open_verified_payload(
                options["--task-payload"], options["--task-sha256"], "task"
            )
    except _PayloadError as exc:
        if task_fd >= 0:
            os.close(task_fd)
        return _fail(EXIT_PAYLOAD, str(exc))

    # Exclusive, non-following creation: an existing entry or a symlink
    # (dangling included) fails here, before Claude is ever invoked, and
    # nothing pre-existing is overwritten or adopted. 0600: the stream is
    # private transcript data.
    try:
        fd = os.open(
            dest,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as exc:
        if task_fd >= 0:
            os.close(task_fd)
        return _fail(
            EXIT_DEST,
            f"cannot create stream file {dest} exclusively ({exc}); "
            "refusing to overwrite, adopt, or follow an existing destination",
        )
    try:
        # argv exec only — no shell, no pipeline, no redirection strings.
        # The child inherits the stream FD as stdout, so every byte Claude
        # writes lands in the stream unmodified; stderr stays on the tmux
        # pane. stdin is the verified task payload when one was given.
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=fd,
                stdin=task_fd if task_fd >= 0 else None,
            )
        except (OSError, ValueError) as exc:
            return _fail(EXIT_SPAWN, f"cannot execute {cmd[0]}: {exc}")
        returncode = proc.wait()
    finally:
        for open_fd in (fd, task_fd):
            if open_fd >= 0:
                try:
                    os.close(open_fd)
                except OSError:
                    pass
    if returncode < 0:
        return 128 - returncode  # killed by signal N -> 128 + N
    return returncode


if __name__ == "__main__":
    sys.exit(main())
