"""Capture wrapper contract (Task 8, runner→watchdog terminal evidence).

The wrapper executes the exact Claude argv WITHOUT a shell and hands the
child a freshly created, exclusive, mode-0600 stream file as stdout. It
never parses, alters, summarizes, retries, or synthesizes JSON events; it
propagates the child's exit status; and it fails closed — without invoking
Claude and without touching existing data — when the destination already
exists, is a symlink, or cannot be created safely. Fake executables only;
no Claude API, no tmux.
"""

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import capture

SID = "55555555-5555-4555-8555-555555555555"

# A realistic CLI `--output-format stream-json` transcript: one top-level
# terminal result, multibyte UTF-8, and an unterminated trailing line —
# the wrapper must reproduce every byte, including the missing newline.
TERMINAL_RESULT = json.dumps(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "done — résumé ✓",
        "stop_reason": "end_turn",
        "session_id": SID,
    },
    ensure_ascii=False,
)
STREAM_PAYLOAD = (
    json.dumps({"type": "system", "subtype": "init", "session_id": SID})
    + "\n"
    + json.dumps(
        {
            "type": "assistant",
            "session_id": SID,
            "message": {
                "id": "msg_01",
                "model": "claude-fable-5",
                "content": [{"type": "text", "text": "committed ✓"}],
            },
        },
        ensure_ascii=False,
    )
    + "\n"
    + TERMINAL_RESULT
    + "\n"
    + '{"type":"in-progress-trailing'
).encode("utf-8")


class CaptureFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.dest = self.base / "stream.jsonl"
        self.marker = self.base / "claude-was-invoked"

    def fake_claude(self, payload=STREAM_PAYLOAD, exit_code=0, kill_signal=None):
        """A fake Claude binary (test double): emits ``payload`` on stdout,
        touches an invocation marker, then exits/kills itself as asked."""
        payload_path = self.base / "payload.bin"
        payload_path.write_bytes(payload)
        script = "#!/bin/sh\n"
        script += f": > \"{self.marker}\"\n"
        script += f"cat \"{payload_path}\"\n"
        if kill_signal is not None:
            script += f"kill -{kill_signal} $$\n"
        script += f"exit {exit_code}\n"
        binary = self.base / "claude"
        binary.write_text(script, encoding="utf-8")
        binary.chmod(0o755)
        return binary

    def run_wrapper(self, *argv):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            rc = capture.main(list(argv))
        return rc, err.getvalue()


class TestCaptureCopiesStream(CaptureFixture):
    def test_copies_terminal_result_stream_byte_for_byte(self):
        claude = self.fake_claude()
        rc, err = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(self.dest.read_bytes(), STREAM_PAYLOAD)
        # The stream really carries the structured terminal evidence: every
        # complete line is intact JSON and exactly one is a terminal result.
        lines = self.dest.read_text(encoding="utf-8").splitlines()
        complete = [json.loads(line) for line in lines[:-1]]
        results = [r for r in complete if r.get("type") == "result"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["subtype"], "success")
        self.assertIs(results[0]["is_error"], False)

    def test_stream_file_mode_is_0600(self):
        claude = self.fake_claude()
        rc, _ = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, 0)
        mode = stat.S_IMODE(os.stat(self.dest).st_mode)
        self.assertEqual(mode, 0o600, oct(mode))

    def test_propagates_nonzero_exit(self):
        claude = self.fake_claude(exit_code=7)
        rc, _ = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, 7)
        # Bytes written before the failure are preserved evidence.
        self.assertEqual(self.dest.read_bytes(), STREAM_PAYLOAD)

    def test_signal_death_maps_to_128_plus_signal(self):
        claude = self.fake_claude(kill_signal=15)
        rc, _ = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, 143)

    def test_passes_exact_argv_through(self):
        # Arguments after the fake binary reach it verbatim (no shell
        # re-splitting): the fake echoes "$#" so word count is provable.
        binary = self.base / "claude"
        binary.write_text('#!/bin/sh\nprintf "%s" "$#"\n', encoding="utf-8")
        binary.chmod(0o755)
        rc, _ = self.run_wrapper(
            "--dest", str(self.dest), "--", str(binary),
            "--model", "claude-fable-5", "-p", "two words; still one arg",
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "4")


class TestCaptureFailsClosed(CaptureFixture):
    def test_existing_destination_fails_without_invoking_claude(self):
        self.dest.write_text("precious prior evidence\n", encoding="utf-8")
        claude = self.fake_claude()
        rc, err = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, capture.EXIT_DEST)
        self.assertIn("refusing", err)
        self.assertFalse(self.marker.exists(), "claude was invoked")
        self.assertEqual(
            self.dest.read_text(encoding="utf-8"), "precious prior evidence\n"
        )

    def test_symlink_destination_fails_without_following(self):
        victim = self.base / "victim.jsonl"
        victim.write_text("victim data\n", encoding="utf-8")
        self.dest.symlink_to(victim)
        claude = self.fake_claude()
        rc, _ = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, capture.EXIT_DEST)
        self.assertFalse(self.marker.exists(), "claude was invoked")
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim data\n")

    def test_dangling_symlink_destination_fails_closed(self):
        self.dest.symlink_to(self.base / "nowhere.jsonl")
        claude = self.fake_claude()
        rc, _ = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, capture.EXIT_DEST)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.base / "nowhere.jsonl").exists())

    def test_uncreatable_destination_fails_closed(self):
        claude = self.fake_claude()
        rc, _ = self.run_wrapper(
            "--dest", str(self.base / "missing-dir" / "stream.jsonl"),
            "--", str(claude),
        )
        self.assertEqual(rc, capture.EXIT_DEST)
        self.assertFalse(self.marker.exists())

    def test_relative_destination_refused(self):
        claude = self.fake_claude()
        rc, err = self.run_wrapper("--dest", "stream.jsonl", "--", str(claude))
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertIn("absolute", err)
        self.assertFalse(self.marker.exists())

    def test_usage_errors_never_invoke_anything(self):
        claude = self.fake_claude()
        bad_argvs = (
            [],
            ["--dest", str(self.dest)],                    # no separator
            ["--dest", str(self.dest), "--"],              # no command
            [str(claude)],                                 # no --dest
            ["--", str(claude)],                           # separator first
        )
        for argv in bad_argvs:
            rc, _ = self.run_wrapper(*argv)
            self.assertEqual(rc, capture.EXIT_USAGE, argv)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_spawn_failure_is_reported_not_raised(self):
        rc, err = self.run_wrapper(
            "--dest", str(self.dest), "--", str(self.base / "no-such-claude")
        )
        self.assertEqual(rc, capture.EXIT_SPAWN)
        self.assertIn("no-such-claude", err)


class TestCaptureRefusesRelativeCommand(CaptureFixture):
    """M2 capture side: a relative command argv[0] is a usage refusal BEFORE
    the destination is created and before anything can execute, making the
    module docstring's 'relative/malformed argv is a refusal' promise true.
    tmux runs the wrapper with cwd changed to the project repo, so a
    relative argv[0] no longer names what the runner verified."""

    def chdir(self, path):
        prev = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, prev)

    def test_relative_argv0_refused_before_dest_and_never_executes(self):
        # A cwd-relative executable that WOULD run — and prove it via the
        # invocation marker — if the wrapper let a relative argv[0] through.
        self.chdir(self.base)
        self.fake_claude()
        rc, err = self.run_wrapper("--dest", str(self.dest), "--", "./claude")
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertIn("absolute", err)
        self.assertFalse(self.dest.exists(),
                         "refusal must come before destination creation")
        self.assertFalse(self.marker.exists(), "claude was invoked")

    def test_bare_argv0_refused_without_path_lookup_or_payload_echo(self):
        # A bare name would resolve through the tmux-environment PATH; the
        # refusal must name only argv[0], never the private task payload.
        # Fixture composed at runtime (and not named bare `secret`) so this
        # tracked file never contains a credential-shaped literal.
        secret_payload = "SECRET-TASK-BODY " + "sk-" + "ant-fixture000"
        rc, err = self.run_wrapper(
            "--dest", str(self.dest), "--",
            "no-such-relative-claude-xyz", "-p", secret_payload,
        )
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertIn("no-such-relative-claude-xyz", err)
        self.assertNotIn("SECRET-TASK-BODY", err)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.marker.exists())


class PayloadFixture(CaptureFixture):
    """Harness for the 0.3.0b1 run-scoped payload mechanism: brief and task
    text live in private 0600 files, verified by sha256 and delivered by the
    wrapper (brief via exactly-one placeholder substitution in the Claude
    argv, task via stdin) — never on the tmux command line."""

    BRIEF_TEXT = "Product sentence.\n\nBrief body — bounded ✓\n"
    TASK_TEXT = "# Task: payload fixture\n\nlarge task body…\n"

    def setUp(self):
        super().setUp()
        import hashlib

        self.brief_payload = self.base / "brief.payload"
        self.brief_payload.write_bytes(self.BRIEF_TEXT.encode("utf-8"))
        self.brief_sha = hashlib.sha256(
            self.BRIEF_TEXT.encode("utf-8")).hexdigest()
        self.task_payload = self.base / "task.payload"
        self.task_payload.write_bytes(self.TASK_TEXT.encode("utf-8"))
        self.task_sha = hashlib.sha256(
            self.TASK_TEXT.encode("utf-8")).hexdigest()
        # Fake claude proving what actually reached it: argv → argv.txt
        # (one arg per line), stdin → stdin.txt.
        self.argv_out = self.base / "argv.txt"
        self.stdin_out = self.base / "stdin.txt"
        script = "#!/bin/sh\n"
        script += f": > \"{self.marker}\"\n"
        script += f'for a in "$@"; do printf "%s\\n" "$a"; done > "{self.argv_out}"\n'
        script += f'cat > "{self.stdin_out}"\n'
        script += "exit 0\n"
        self.recording_claude = self.base / "claude"
        self.recording_claude.write_text(script, encoding="utf-8")
        self.recording_claude.chmod(0o755)

    def payload_argv(self, *claude_args, brief=True, task=True):
        argv = ["--dest", str(self.dest)]
        if brief:
            argv += ["--brief-payload", str(self.brief_payload),
                     "--brief-sha256", self.brief_sha]
        if task:
            argv += ["--task-payload", str(self.task_payload),
                     "--task-sha256", self.task_sha]
        argv += ["--", str(self.recording_claude), *claude_args]
        return argv


class TestCapturePayloadDelivery(PayloadFixture):
    def test_brief_placeholder_is_substituted_and_task_arrives_on_stdin(self):
        rc, err = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        ))
        self.assertEqual(rc, 0, err)
        # The fake claude wrote each argv word followed by one newline: the
        # placeholder slot must carry the exact brief text, nothing else.
        argv_text = self.argv_out.read_text(encoding="utf-8")
        self.assertEqual(
            argv_text,
            "--append-system-prompt\n" + self.BRIEF_TEXT + "\n" + "-p\n",
        )
        self.assertNotIn(capture.BRIEF_PLACEHOLDER, argv_text)
        self.assertEqual(
            self.stdin_out.read_text(encoding="utf-8"), self.TASK_TEXT
        )

    def test_placeholder_constant_matches_the_runner(self):
        from fable_session import runner

        self.assertEqual(capture.BRIEF_PLACEHOLDER, runner.BRIEF_PLACEHOLDER)

    def test_brief_hash_mismatch_fails_closed_before_anything_runs(self):
        self.brief_payload.write_bytes(b"tampered after hashing\n")
        rc, err = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        ))
        self.assertEqual(rc, capture.EXIT_PAYLOAD)
        self.assertIn("sha256", err)
        self.assertNotIn("tampered", err, "payload text must never be echoed")
        self.assertFalse(self.marker.exists(), "claude was invoked")
        self.assertFalse(self.dest.exists(),
                         "refusal must come before destination creation")

    def test_task_hash_mismatch_fails_closed(self):
        self.task_payload.write_bytes(b"swapped task\n")
        rc, err = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        ))
        self.assertEqual(rc, capture.EXIT_PAYLOAD)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_symlinked_payload_is_refused_not_followed(self):
        real = self.base / "elsewhere.payload"
        real.write_bytes(self.BRIEF_TEXT.encode("utf-8"))
        self.brief_payload.unlink()
        self.brief_payload.symlink_to(real)
        rc, _ = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        ))
        self.assertEqual(rc, capture.EXIT_PAYLOAD)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_missing_payload_file_is_refused(self):
        self.task_payload.unlink()
        rc, _ = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        ))
        self.assertEqual(rc, capture.EXIT_PAYLOAD)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_relative_payload_path_is_a_usage_error(self):
        rc, err = self.run_wrapper(
            "--dest", str(self.dest),
            "--brief-payload", "brief.payload",
            "--brief-sha256", self.brief_sha,
            "--", str(self.recording_claude),
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        )
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertIn("absolute", err)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_placeholder_count_must_be_exactly_one_with_brief_payload(self):
        for args in (
            ("-p",),  # zero placeholders
            ("--append-system-prompt", capture.BRIEF_PLACEHOLDER,
             "-p", capture.BRIEF_PLACEHOLDER),  # two placeholders
        ):
            with self.subTest(args=args):
                rc, _ = self.run_wrapper(*self.payload_argv(*args))
                self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_unresolved_placeholder_without_payload_never_executes(self):
        rc, err = self.run_wrapper(*self.payload_argv(
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
            brief=False, task=False,
        ))
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_payload_flag_without_hash_is_a_usage_error(self):
        rc, _ = self.run_wrapper(
            "--dest", str(self.dest),
            "--brief-payload", str(self.brief_payload),
            "--", str(self.recording_claude),
            "--append-system-prompt", capture.BRIEF_PLACEHOLDER, "-p",
        )
        self.assertEqual(rc, capture.EXIT_USAGE)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())

    def test_plain_mode_without_payloads_still_works(self):
        claude = self.fake_claude()
        rc, err = self.run_wrapper("--dest", str(self.dest), "--", str(claude))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.dest.read_bytes(), STREAM_PAYLOAD)


class TestCaptureAsScript(CaptureFixture):
    def test_runs_by_path_without_package_or_shell(self):
        # tmux executes [python, capture.py, ...] by absolute path in an
        # environment that need not have the package importable.
        claude = self.fake_claude()
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        proc = subprocess.run(
            [
                sys.executable, str(Path(capture.__file__).resolve()),
                "--dest", str(self.dest), "--", str(claude),
            ],
            capture_output=True,
            cwd="/",
            env=env,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.dest.read_bytes(), STREAM_PAYLOAD)
        # The wrapper's own stdout stays empty: it never mirrors, reprints,
        # or summarizes the private stream.
        self.assertEqual(proc.stdout, b"")

    def test_source_is_stdlib_only_and_never_parses_json(self):
        source = Path(capture.__file__).resolve().read_text(encoding="utf-8")
        # No JSON handling: the wrapper must not parse, alter, or synthesize
        # stream events. No package imports: it must run by path. No shell.
        self.assertNotIn("import json", source)
        self.assertNotIn("from .", source)
        self.assertNotIn("from fable_session", source)
        for shell_marker in ("bash -c", "sh -c", "shell=True", "os.system"):
            self.assertNotIn(shell_marker, source)


if __name__ == "__main__":
    unittest.main()
