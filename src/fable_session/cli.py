"""``fable-session``: the one canonical console command.

Dispatches to the three subcommands and forwards the remaining argv
verbatim — every flag, exit code, stdout line, and stderr line belongs to
the subcommand implementation:

- ``fable-session run``    build (and explicitly launch) a pinned, bounded
                           Claude Code session (``runner.py``);
- ``fable-session audit``  post-run model-purity audit of one JSONL
                           transcript (``model_audit.py``);
- ``fable-session watch``  exact-lane lifecycle watchdog for one run
                           manifest (``watchdog.py``).

There is deliberately no short alias: nothing named ``fs`` is ever
registered or accepted. The dispatcher itself owns only ``--help``/``-h``,
``--version``, and unknown-command errors (usage errors exit 2, matching
argparse conventions).
"""

from __future__ import annotations

import sys

from . import __version__, model_audit, runner, watchdog

PROG = "fable-session"

_USAGE = f"usage: {PROG} [-h] [--version] {{run,audit,watch}} ..."

_HELP = f"""{_USAGE}

Bounded, pinned Claude Code sessions: build a bounded context brief, pin
the requested model with no automatic fallback, and verify the session
from its own structured evidence. This tool never bypasses safeguards.

commands:
  run     build (and explicitly launch) a pinned, bounded Claude Code
          session; --dry-run is the default and starts nothing
  audit   post-run model-purity audit of one completed JSONL transcript
          (PURE=0, MIXED=1, UNKNOWN/error=2)
  watch   monitor exactly one run manifest's lane and emit structured
          lifecycle events

options:
  -h, --help  show this help message and exit
  --version   show the version and exit

Run '{PROG} <command> --help' for the options of one command.
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(_USAGE, file=sys.stderr)
        print(f"{PROG}: error: a command is required (run, audit, or watch)",
              file=sys.stderr)
        return 2
    head, rest = argv[0], argv[1:]
    if head in ("-h", "--help"):
        print(_HELP, end="")
        return 0
    if head == "--version":
        print(f"{PROG} {__version__}")
        return 0
    dispatch = {
        "run": (runner.main, "fable-session run"),
        "audit": (model_audit.main, "fable-session audit"),
        "watch": (watchdog.main, "fable-session watch"),
    }
    if head not in dispatch:
        print(_USAGE, file=sys.stderr)
        print(f"{PROG}: error: unknown command '{head}' "
              "(choose from run, audit, watch)", file=sys.stderr)
        return 2
    command_main, prog = dispatch[head]
    try:
        return command_main(rest, prog=prog)
    except SystemExit as exc:  # argparse --help (0) or usage error (2)
        return int(exc.code or 0)


if __name__ == "__main__":
    sys.exit(main())
