"""Shell-free stdout capture wrapper for runner-launched Claude lanes.

``fable-session run`` starts this wrapper (by absolute file path, argv
only) inside the new tmux session:

    <python> capture.py --dest /abs/run-dir/stream.jsonl -- <claude argv...>

It creates the destination stream file exclusively (``O_CREAT | O_EXCL |
O_NOFOLLOW``, mode 0600 — the stream is private transcript data), executes
the exact Claude argv WITHOUT a shell, and hands the child that file
descriptor as stdout: the kernel writes Claude's structured
``--output-format stream-json`` output — including the top-level terminal
``result`` event the watchdog and model audit require — byte-for-byte into
the stream. The wrapper never reads, parses, alters, summarizes, retries,
or synthesizes stream events, and never mirrors the private stream to its
own stdout. Claude's stderr and stdin stay attached to the tmux pane.

Fail-closed rules:

- an existing destination (file, directory, or symlink — dangling or not)
  is never overwritten, adopted, or followed: exit ``EXIT_DEST`` before
  Claude is invoked;
- a destination that cannot be created or a relative/malformed argv is a
  refusal (``EXIT_DEST`` / ``EXIT_USAGE``), never a traceback;
- a Claude binary that cannot be executed is reported as ``EXIT_SPAWN``;
- otherwise the wrapper exits with Claude's own exit status (a
  signal-killed child maps to the conventional ``128 + signal``).

This file is intentionally self-contained (stdlib only, no package
imports) so tmux can execute it by path in environments where the package
is not importable. The documented same-UID threat model applies: another
process of the same user can remove or replace the stream after creation;
this tool does not defend against its own user.
"""

from __future__ import annotations

import os
import subprocess
import sys

EXIT_USAGE = 2
EXIT_DEST = 3
EXIT_SPAWN = 4

_USAGE = "usage: capture.py --dest /abs/stream.jsonl -- <claude argv...>"


def _fail(code: int, message: str) -> int:
    print(f"fable-session-capture: error: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 4 or argv[0] != "--dest" or argv[2] != "--":
        return _fail(EXIT_USAGE, _USAGE)
    dest, cmd = argv[1], argv[3:]
    if not os.path.isabs(dest):
        return _fail(EXIT_USAGE, f"--dest must be absolute, got '{dest}'")
    if not os.path.isabs(cmd[0]):
        # tmux runs this wrapper with cwd changed to the project repo, so a
        # relative argv[0] would resolve against that repo (or PATH) — not
        # against whatever the runner verified. Refused here, before the
        # destination is created and before anything can execute. Only
        # argv[0] is echoed: later argv words carry private prompt payloads.
        return _fail(
            EXIT_USAGE,
            f"command executable must be an absolute path, got '{cmd[0]}'",
        )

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
        return _fail(
            EXIT_DEST,
            f"cannot create stream file {dest} exclusively ({exc}); "
            "refusing to overwrite, adopt, or follow an existing destination",
        )
    try:
        # argv exec only — no shell, no pipeline, no redirection strings.
        # The child inherits the stream FD as stdout, so every byte Claude
        # writes lands in the stream unmodified; stderr/stdin stay on the
        # tmux pane.
        try:
            proc = subprocess.Popen(cmd, stdout=fd)
        except (OSError, ValueError) as exc:
            return _fail(EXIT_SPAWN, f"cannot execute {cmd[0]}: {exc}")
        returncode = proc.wait()
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if returncode < 0:
        return 128 - returncode  # killed by signal N -> 128 + N
    return returncode


if __name__ == "__main__":
    sys.exit(main())
