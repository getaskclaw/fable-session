"""Canonical CLI contract: one `fable-session` command with `run`, `audit`,
and `watch` subcommands.

The dispatcher forwards the remaining argv verbatim to the renamed
implementation modules, preserves their stdout/stderr and exit codes, and
never registers anything named `fs`.
"""

import contextlib
import importlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SID = "33333333-3333-4333-8333-333333333333"


def run_cli(argv):
    cli = importlib.import_module("fable_session.cli")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class TestTopLevel(unittest.TestCase):
    def test_help_lists_all_three_subcommands(self):
        rc, out, err = run_cli(["--help"])
        self.assertEqual(rc, 0)
        self.assertIn("fable-session", out)
        for command in ("run", "audit", "watch"):
            self.assertIn(command, out)

    def test_h_is_help(self):
        rc, out, err = run_cli(["-h"])
        self.assertEqual(rc, 0)
        for command in ("run", "audit", "watch"):
            self.assertIn(command, out)

    def test_no_arguments_is_a_usage_error(self):
        rc, out, err = run_cli([])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("usage", err.lower())

    def test_unknown_subcommand_is_a_usage_error(self):
        rc, out, err = run_cli(["frobnicate"])
        self.assertEqual(rc, 2)
        self.assertIn("frobnicate", err)
        self.assertIn("run", err)  # the error names the valid commands

    def test_version_reports_fable_session(self):
        fable_session = importlib.import_module("fable_session")
        rc, out, err = run_cli(["--version"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), f"fable-session {fable_session.__version__}")

    def test_fs_is_not_a_command(self):
        # `fs` is never shipped: not as a console script (see the migration
        # tests) and not as a hidden subcommand or alias either. Exit code 2
        # alone cannot prove that — a dispatched `fs` alias whose subcommand
        # usage-errors also exits 2 — so require the dispatcher's own
        # rejection text and an untouched stdout.
        rc, out, err = run_cli(["fs"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown command 'fs'", err)


class TestSubcommandHelp(unittest.TestCase):
    def test_run_help_uses_the_canonical_prog(self):
        rc, out, err = run_cli(["run", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("fable-session run", out)
        self.assertIn("--dry-run", out)

    def test_audit_help_uses_the_canonical_prog(self):
        rc, out, err = run_cli(["audit", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("fable-session audit", out)
        self.assertIn("--transcript", out)

    def test_watch_help_uses_the_canonical_prog(self):
        rc, out, err = run_cli(["watch", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("fable-session watch", out)
        self.assertIn("--manifest", out)


class TestForwardingAndExitCodes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def write_completed_lane(self):
        transcript = self.base / f"{SID}.jsonl"
        transcript.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "assistant",
                            "session_id": SID,
                            "message": {
                                "id": "msg_01",
                                "model": "claude-fable-5",
                                "content": [{"type": "text", "text": "done"}],
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "result",
                            "subtype": "success",
                            "is_error": False,
                            "result": "ok",
                            "stop_reason": "end_turn",
                            "session_id": SID,
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        manifest = self.base / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "model": "claude-fable-5",
                    "session_id": SID,
                    "expected_transcript_path": str(transcript),
                    "tmux_session": None,
                }
            ),
            encoding="utf-8",
        )
        return transcript, manifest

    def test_audit_forwards_arguments_and_exit_code(self):
        transcript, _ = self.write_completed_lane()
        rc, out, err = run_cli(
            ["audit", "--transcript", str(transcript),
             "--requested-model", "claude-fable-5"]
        )
        self.assertEqual(rc, 0)
        self.assertIn("verdict: PURE", out)
        self.assertEqual(err, "")

    def test_audit_mixed_exit_code_passes_through(self):
        transcript, _ = self.write_completed_lane()
        rc, out, err = run_cli(
            ["audit", "--transcript", str(transcript),
             "--requested-model", "claude-other-model"]
        )
        self.assertEqual(rc, 1)
        self.assertIn("verdict: MIXED", out)

    def test_audit_error_goes_to_stderr_with_canonical_prefix(self):
        rc, out, err = run_cli(
            ["audit", "--transcript", "relative.jsonl",
             "--requested-model", "claude-fable-5"]
        )
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("fable-session audit: error:", err)

    def test_watch_once_forwards_and_emits_completed(self):
        _, manifest = self.write_completed_lane()
        rc, out, err = run_cli(["watch", "--manifest", str(manifest), "--once"])
        self.assertEqual(rc, 0)
        events = [json.loads(line) for line in out.splitlines() if line]
        self.assertEqual([ev["event"] for ev in events], ["completed"])
        self.assertEqual(err, "")

    def test_watch_error_uses_canonical_prefix(self):
        rc, out, err = run_cli(["watch", "--manifest", "relative.json", "--once"])
        self.assertEqual(rc, 2)
        self.assertIn("fable-session watch: error:", err)

    def test_run_error_uses_canonical_prefix(self):
        rc, out, err = run_cli(["run", "--project", "example",
                                "--task", "relative.md"])
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run: error:", err)

    def test_run_usage_error_exits_2(self):
        # argparse usage error inside the subcommand: exit code 2, usage on
        # stderr, and the canonical prog name in the message.
        rc, out, err = run_cli(["run"])
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run", err)


if __name__ == "__main__":
    unittest.main()
