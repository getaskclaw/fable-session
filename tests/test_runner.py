"""Runner contract: deterministic dry-run (Task 4) and safe launch (Task 5),
plus the structured-stream terminal-evidence capture contract (Task 8)."""

import contextlib
import datetime
import errno
import io
import json
import os
import re
import stat
import sys
import tempfile
import textwrap
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import model_audit, runner, watchdog
from fable_session.runner import (
    FORBIDDEN_FLAGS,
    RunnerError,
    build_command,
    expected_transcript_path,
    find_claude,
    redact_command,
)

PRODUCT = "Internal data dashboard built with Vue and FastAPI."

PROFILE_TOML = textwrap.dedent(
    f"""\
    version = 1
    product = "{PRODUCT}"
    context_mode = "append"
    max_brief_bytes = 2048
    allowed_roots = ["backend", "tests"]
    """
)

TASK_MD = textwrap.dedent(
    """\
    # Task: add export endpoint

    ## Goal
    Add a CSV export endpoint for the station table without changing auth.

    ## Checks
    - python3 -m unittest discover -s tests

    ## Boundaries
    - no new dependencies

    ## Report
    - changed files and test output
    """
)


def fake_git_run(argv, **kwargs):
    """subprocess.run stand-in for dry-run tests: only git may be called."""
    assert argv[0] == "git", f"unexpected subprocess in dry-run: {argv}"
    return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")


class RunnerFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        (self.repo / "agent-context" / "profiles").mkdir(parents=True)
        self.profile_path = self.repo / "agent-context/profiles/fable-5.toml"
        self.profile_path.write_text(PROFILE_TOML, encoding="utf-8")
        self.task_path = self.base / "task.md"
        self.task_path.write_text(TASK_MD, encoding="utf-8")
        self.claude_bin = self.base / "claude"
        self.claude_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.claude_bin.chmod(0o755)
        self.state_dir = self.base / "state"
        self.registry = self.base / "projects.toml"
        self.registry.write_text(
            textwrap.dedent(
                f"""\
                [project.example]
                repo = "{self.repo}"
                profile = "agent-context/profiles/fable-5.toml"
                model = "claude-fable-5"
                effort = "high"
                fallback = "stop"
                permission_mode = "acceptEdits"
                tmux_prefix = "ex-"
                """
            ),
            encoding="utf-8",
        )

    def argv(self, *extra):
        return [
            "--project", "example",
            "--task", str(self.task_path),
            "--registry", str(self.registry),
            "--state-dir", str(self.state_dir),
            "--claude-bin", str(self.claude_bin),
            *extra,
        ]

    def invoke(self, *extra, run_side_effect=fake_git_run):
        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return run_side_effect(argv, **kwargs)

        out = io.StringIO()
        with mock.patch.object(runner.subprocess, "run", side_effect=recording):
            rc = runner.run(self.argv(*extra), out=out)
        return rc, out.getvalue(), calls

    def read_manifest(self):
        manifests = sorted((self.state_dir / "runs").glob("*/manifest.json"))
        self.assertEqual(len(manifests), 1, manifests)
        return json.loads(manifests[0].read_text(encoding="utf-8")), manifests[0]

    def set_permission_mode(self, mode):
        self.registry.write_text(
            self.registry.read_text(encoding="utf-8").replace(
                'permission_mode = "acceptEdits"',
                f'permission_mode = "{mode}"',
            ),
            encoding="utf-8",
        )

    def set_context_mode(self, mode):
        self.profile_path.write_text(
            PROFILE_TOML.replace('context_mode = "append"', f'context_mode = "{mode}"'),
            encoding="utf-8",
        )

    def invoke_launch(self, *extra, side_effect=None):
        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"):
            return self.invoke(
                *extra, run_side_effect=side_effect or fake_tmux_run()
            )

    @staticmethod
    def split_wrapper(tmux_argv):
        """(wrapper argv, claude argv) from one tmux new-session argv: the
        wrapper follows tmux's `--`, the Claude command follows the
        wrapper's own (last) `--` separator."""
        wrapper_cmd = tmux_argv[8:]
        sep = len(wrapper_cmd) - 1 - wrapper_cmd[::-1].index("--")
        return wrapper_cmd, wrapper_cmd[sep + 1:]


class TestAbsoluteRuntimePaths(RunnerFixture):
    """M1/M2 (Fable 5 max audit): every runtime path that crosses the
    runner→tmux→capture boundary must be one lexically absolute path,
    anchored in the runner caller's cwd, BEFORE tmux changes cwd to the
    project repo. M1: a relative ``--state-dir`` reached the manifest and
    capture ``--dest`` as-is, so a 'launched' lane died on capture's
    relative-dest refusal. M2: a relative explicit ``--claude-bin`` was
    verified from the caller cwd but recorded/executed unchanged, so the
    repo cwd (or PATH) could resolve it to a different program."""

    def chdir(self, path):
        prev = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, prev)

    def invoke_recording_launch(self, argv):
        calls = []

        def recording(a, **kw):
            calls.append(list(a))
            return fake_tmux_run()(a, **kw)

        out = io.StringIO()
        with mock.patch.object(runner.shutil, "which",
                               return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=recording):
            rc = runner.run(argv, out=out)
        return rc, out.getvalue(), calls

    @staticmethod
    def read_manifest_under(state_root):
        manifests = sorted((state_root / "runs").glob("*/manifest.json"))
        assert len(manifests) == 1, manifests
        return json.loads(manifests[0].read_text(encoding="utf-8"))

    def test_relative_state_dir_launch_records_absolute_stream_paths(self):
        # M1 reproduction: `--state-dir rel-state --launch` from a known cwd.
        # The manifest and the capture --dest must carry the SAME absolute
        # stream path under <cwd>/rel-state — never the raw relative input
        # that capture would refuse after tmux changed cwd.
        self.chdir(self.base)
        argv = self.argv("--launch", "--tmux", "ex-demo")
        argv[argv.index(str(self.state_dir))] = "rel-state"
        rc, _, calls = self.invoke_recording_launch(argv)
        self.assertEqual(rc, 0)

        state_root = self.base / "rel-state"
        manifest = self.read_manifest_under(state_root)
        self.assertEqual(manifest["status"], "launched")
        expected = manifest["expected_transcript_path"]
        self.assertTrue(os.path.isabs(expected), expected)
        self.assertEqual(
            Path(expected),
            state_root / "runs" / manifest["run_id"] / "stream.jsonl",
        )
        self.assertTrue(os.path.isabs(manifest["native_transcript_path"]),
                        manifest["native_transcript_path"])
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]][0]
        wrapper_cmd = new_session[8:]
        self.assertEqual(wrapper_cmd[2], "--dest")
        self.assertEqual(wrapper_cmd[3], expected,
                         "capture --dest and the manifest must name the same "
                         "absolute stream path")

    def test_relative_state_dir_dry_run_records_absolute_stream_path(self):
        self.chdir(self.base)
        argv = self.argv()
        argv[argv.index(str(self.state_dir))] = "rel-state"
        out = io.StringIO()
        with mock.patch.object(runner.subprocess, "run",
                               side_effect=fake_git_run):
            rc = runner.run(argv, out=out)
        self.assertEqual(rc, 0)
        state_root = self.base / "rel-state"
        manifest = self.read_manifest_under(state_root)
        expected = manifest["expected_transcript_path"]
        self.assertTrue(os.path.isabs(expected), expected)
        self.assertEqual(
            Path(expected),
            state_root / "runs" / manifest["run_id"] / "stream.jsonl",
        )

    def test_relative_state_dir_normalization_does_not_resolve_symlinks(self):
        # The M1 repair must be lexical absolutization only: a symlinked
        # state root stays visible to the component-wise O_NOFOLLOW checks
        # and is rejected. A resolve()-based normalization would silently
        # follow the link instead.
        self.chdir(self.base)
        real = self.base / "real-state"
        real.mkdir()
        (self.base / "link-state").symlink_to(real)
        argv = self.argv()
        argv[argv.index(str(self.state_dir))] = "link-state"
        with mock.patch.object(runner.subprocess, "run",
                               side_effect=fake_git_run):
            with self.assertRaisesRegex(runner.state.StateError, "symlink"):
                runner.run(argv, out=io.StringIO())
        self.assertEqual(list(real.iterdir()), [])

    def test_relative_claude_bin_launch_normalizes_to_caller_cwd(self):
        # M2 reproduction: `--claude-bin claude` names <cwd>/claude at
        # verification time. The manifest and the launched capture argv must
        # carry that one absolute path — never the relative token, which the
        # repo cwd or tmux-environment PATH could rebind to another program.
        self.chdir(self.base)
        argv = self.argv("--launch", "--tmux", "ex-demo")
        argv[argv.index(str(self.claude_bin))] = "claude"
        rc, _, calls = self.invoke_recording_launch(argv)
        self.assertEqual(rc, 0)

        manifest, _ = self.read_manifest()
        self.assertTrue(os.path.isabs(manifest["claude_bin"]),
                        manifest["claude_bin"])
        self.assertEqual(manifest["claude_bin"], str(self.base / "claude"))
        self.assertEqual(manifest["command_redacted"][0],
                         str(self.base / "claude"))
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]][0]
        _, claude_cmd = self.split_wrapper(new_session)
        self.assertEqual(claude_cmd[0], str(self.base / "claude"))

    def test_find_claude_relative_explicit_resolves_against_cwd(self):
        self.chdir(self.base)
        found = find_claude(explicit=Path("claude"))
        self.assertTrue(found.is_absolute(), found)
        self.assertEqual(found, self.base / "claude")

    def test_find_claude_relative_explicit_errors_stay_clear(self):
        # Normalization must not blur the existing refusals: a missing or
        # non-executable relative --claude-bin still fails with the same
        # clear messages.
        self.chdir(self.base)
        with self.assertRaisesRegex(RunnerError, "not found.*--claude-bin"):
            find_claude(explicit=Path("no-such-claude"))
        blunt = self.base / "blunt"
        blunt.write_text("#!/bin/sh\n", encoding="utf-8")
        blunt.chmod(0o644)
        with self.assertRaisesRegex(RunnerError, "not executable"):
            find_claude(explicit=Path("blunt"))

    def test_path_discovery_with_relative_path_entry_returns_absolute(self):
        # Default discovery must also end absolute: a relative PATH entry
        # makes shutil.which return a relative string, which would otherwise
        # flow into the launch argv unanchored.
        self.chdir(self.base)
        relbin = self.base / "relbin"
        relbin.mkdir()
        exe = relbin / "claude"
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
        empty_home = self.base / "empty-home"
        empty_home.mkdir()
        with mock.patch.dict(os.environ, {"PATH": "relbin"}):
            found = find_claude(home=empty_home)
        self.assertTrue(found.is_absolute(), found)
        self.assertEqual(found, exe)
        self.assertTrue(os.access(found, os.X_OK))


class TestBuildCommand(unittest.TestCase):
    @staticmethod
    def build(mode="append", permission_mode="acceptEdits"):
        return build_command(
            Path("/bin/claude"), "claude-fable-5", "high", permission_mode,
            mode, "0000-sid",
        )

    def test_append_mode_command(self):
        cmd = self.build()
        self.assertEqual(cmd, [
            "/bin/claude", "--model", "claude-fable-5", "--effort", "high",
            "--permission-mode", "acceptEdits", "--session-id", "0000-sid",
            "--settings", '{"switchModelsOnFlag": false}',
            "--output-format", "stream-json", "--verbose",
            # Payload-free by construction: the brief slot carries only the
            # placeholder the capture wrapper substitutes, and `-p` has no
            # inline prompt (the task arrives on stdin).
            "--append-system-prompt", runner.BRIEF_PLACEHOLDER, "-p",
        ])

    def test_replace_mode_uses_system_prompt(self):
        cmd = self.build(mode="replace")
        self.assertIn("--system-prompt", cmd)
        self.assertNotIn("--append-system-prompt", cmd)

    def test_no_fallback_resume_or_skip_flags(self):
        cmd = self.build()
        self.assertIn("--dangerously-skip-permissions", FORBIDDEN_FLAGS)
        for flag in FORBIDDEN_FLAGS:
            self.assertNotIn(flag, cmd)
        self.assertNotIn("--fallback-model", cmd)
        self.assertNotIn("bypassPermissions", cmd)

    def test_fallback_stop_is_enforced_via_settings(self):
        cmd = self.build()
        settings = cmd[cmd.index("--settings") + 1]
        self.assertEqual(json.loads(settings), {"switchModelsOnFlag": False})

    def test_bypass_permission_mode_is_rejected(self):
        for bad in ("bypassPermissions", "default", "yolo", ""):
            with self.assertRaises(RunnerError, msg=f"mode {bad!r} accepted"):
                self.build(permission_mode=bad)

    def test_every_safe_cli_mode_builds(self):
        # Mirrors Claude CLI 2.1.206 --permission-mode choices minus
        # bypassPermissions.
        for mode in ("acceptEdits", "auto", "manual", "dontAsk", "plan"):
            cmd = self.build(permission_mode=mode)
            idx = cmd.index("--permission-mode")
            self.assertEqual(cmd[idx + 1], mode)

    def test_redaction_replaces_payloads(self):
        # The built command carries the placeholder, not the brief; the
        # redaction renders it as the brief's hash/size token so manifests
        # and logs describe the effective command without prompt text.
        cmd = self.build()
        redacted = redact_command(cmd, "BRIEF-BODY", "TASK-BODY")
        joined = " ".join(redacted)
        self.assertNotIn("BRIEF-BODY", joined)
        self.assertNotIn("TASK-BODY", joined)
        self.assertNotIn(runner.BRIEF_PLACEHOLDER, joined)
        self.assertIn("<brief sha256=", joined)
        # Defense in depth: literal payloads are still redacted if a
        # command ever carried them.
        legacy = redact_command(
            cmd + ["BRIEF-BODY", "TASK-BODY"], "BRIEF-BODY", "TASK-BODY"
        )
        legacy_joined = " ".join(legacy)
        self.assertNotIn("BRIEF-BODY", legacy_joined)
        self.assertNotIn("TASK-BODY", legacy_joined)
        self.assertIn("<task sha256=", legacy_joined)


class TestHelpers(unittest.TestCase):
    def test_find_claude_prefers_local_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            local = home / ".local" / "bin"
            local.mkdir(parents=True)
            (local / "claude").write_text("#!/bin/sh\n", encoding="utf-8")
            (local / "claude").chmod(0o755)
            self.assertEqual(find_claude(home=home), local / "claude")

    def test_find_claude_falls_back_to_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/claude"):
                self.assertEqual(find_claude(home=Path(tmp)), Path("/usr/bin/claude"))

    def test_find_claude_missing_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(runner.shutil, "which", return_value=None):
                with self.assertRaisesRegex(RunnerError, "not found"):
                    find_claude(home=Path(tmp))

    def test_explicit_claude_bin_must_exist(self):
        with self.assertRaisesRegex(RunnerError, "--claude-bin"):
            find_claude(explicit=Path("/nonexistent/claude"))

    def test_explicit_claude_bin_must_be_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "claude"
            bin_path.write_text("#!/bin/sh\n", encoding="utf-8")
            bin_path.chmod(0o644)
            with self.assertRaisesRegex(RunnerError, "not executable"):
                find_claude(explicit=bin_path)

    def test_local_bin_claude_must_be_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            local = home / ".local" / "bin"
            local.mkdir(parents=True)
            (local / "claude").write_text("#!/bin/sh\n", encoding="utf-8")
            (local / "claude").chmod(0o644)
            with self.assertRaisesRegex(RunnerError, "not executable"):
                find_claude(home=home)

    def test_expected_transcript_path_munges_repo(self):
        path = expected_transcript_path(
            Path("/home/user/work/my_repo.x"), "sid-123", home=Path("/home/user")
        )
        self.assertEqual(
            path,
            Path("/home/user/.claude/projects/-home-user-work-my-repo-x/sid-123.jsonl"),
        )


class TestDryRun(RunnerFixture):
    def test_dry_run_is_default_and_spawns_nothing(self):
        rc, out, calls = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("mode: dry-run", out)
        self.assertIn("nothing was launched", out)
        # Only git branch discovery may run; never claude or tmux.
        self.assertTrue(all(argv[0] == "git" for argv in calls), calls)

    def test_summary_names_required_fields(self):
        rc, out, _ = self.invoke("--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("project: example", out)
        self.assertIn("model claude-fable-5 (effort high, fallback stop)", out)
        self.assertIn(f"repo: {self.repo} (branch feat/example)", out)
        self.assertIn("brief mode: append", out)
        self.assertIn("run manifest: ", out)
        self.assertIn("launch command (redacted): ", out)
        self.assertIn("--append-system-prompt", out)

    def test_output_and_manifest_redact_prompt_content(self):
        rc, out, _ = self.invoke()
        manifest, path = self.read_manifest()
        manifest_text = path.read_text(encoding="utf-8")
        for leak in (PRODUCT, "CSV export endpoint", "no new dependencies"):
            self.assertNotIn(leak, out)
            self.assertNotIn(leak, manifest_text)
        self.assertEqual(rc, 0)

    def test_summary_and_manifest_carry_permission_policy(self):
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("permission mode: acceptEdits", out)
        self.assertIn('switchModelsOnFlag', out)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["permission_mode"], "acceptEdits")
        self.assertEqual(
            json.loads(manifest["no_fallback_settings"]),
            {"switchModelsOnFlag": False},
        )
        redacted = manifest["command_redacted"]
        idx = redacted.index("--permission-mode")
        self.assertEqual(redacted[idx + 1], "acceptEdits")
        self.assertIn("--settings", redacted)

    def test_auto_mode_reaches_command_and_manifest(self):
        self.set_permission_mode("auto")
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("permission mode: auto", out)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["permission_mode"], "auto")
        redacted = manifest["command_redacted"]
        idx = redacted.index("--permission-mode")
        self.assertEqual(redacted[idx + 1], "auto")

    def test_manifest_fields(self):
        self.invoke()
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["mode"], "dry-run")
        self.assertEqual(manifest["status"], "dry-run")
        self.assertEqual(manifest["project"], "example")
        self.assertEqual(manifest["repo"], str(self.repo))
        self.assertEqual(manifest["model"], "claude-fable-5")
        self.assertEqual(manifest["effort"], "high")
        self.assertEqual(manifest["fallback"], "stop")
        self.assertEqual(manifest["brief_mode"], "append")
        self.assertEqual(manifest["profile_path"], "agent-context/profiles/fable-5.toml")
        self.assertEqual(manifest["task_path"], str(self.task_path))
        self.assertIsNone(manifest["start_time"])
        self.assertIsNone(manifest["tmux_session"])
        for key in ("profile_sha256", "task_sha256", "brief_sha256"):
            self.assertRegex(manifest[key], r"^[0-9a-f]{64}$")
        # The watchdog/audit transcript is the runner-owned structured
        # stream; Claude's native session JSONL is preserved separately.
        self.assertTrue(
            manifest["expected_transcript_path"].endswith(
                f"{manifest['run_id']}/stream.jsonl"
            )
        )
        self.assertTrue(
            manifest["native_transcript_path"].endswith(
                f"{manifest['session_id']}.jsonl"
            )
        )
        for flag in FORBIDDEN_FLAGS:
            self.assertNotIn(flag, manifest["command_redacted"])

    def test_dry_run_is_deterministic(self):
        self.invoke()
        first, path_a = self.read_manifest()
        self.invoke()
        second, path_b = self.read_manifest()
        self.assertEqual(path_a, path_b)
        self.assertEqual(first, second)

    def test_replace_mode_flows_to_command(self):
        self.set_context_mode("replace")
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        manifest, _ = self.read_manifest()
        self.assertIn("--system-prompt", manifest["command_redacted"])
        self.assertNotIn("--append-system-prompt", manifest["command_redacted"])

    def test_relative_task_path_fails(self):
        argv = self.argv()
        argv[argv.index(str(self.task_path))] = "task.md"
        with self.assertRaisesRegex(RunnerError, "must be absolute"):
            runner.run(argv, out=io.StringIO())

    def test_main_reports_config_errors_with_exit_2(self):
        stderr = io.StringIO()
        argv = self.argv()
        argv[argv.index("example")] = "nope"
        with mock.patch.object(sys, "stderr", stderr):
            rc = runner.main(argv)
        self.assertEqual(rc, 2)
        self.assertIn("unknown project 'nope'", stderr.getvalue())


def fake_tmux_run(has_session_rc=1, new_session_rc=0):
    """subprocess.run stand-in for launch tests: git + tmux only, no claude."""

    def side(argv, **kwargs):
        if argv[0] == "git":
            return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
        if argv[:2] == ["tmux", "has-session"]:
            return mock.Mock(returncode=has_session_rc, stdout="", stderr="")
        if argv[:2] == ["tmux", "new-session"]:
            return mock.Mock(returncode=new_session_rc, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess in launch test: {argv}")

    return side


class TestLaunch(RunnerFixture):
    """Task 5: explicit launch into a new, never-existing tmux session."""

    def test_launch_requires_explicit_flags(self):
        cases = (
            ["--launch"],                          # no --tmux
            ["--launch", "--dry-run", "--tmux", "ex-a"],  # mutually exclusive
            ["--tmux", "ex-a"],                    # --tmux without --launch
        )
        for extra in cases:
            with self.assertRaises(RunnerError, msg=f"accepted: {extra}"):
                self.invoke_launch(*extra)

    def test_launch_rejects_foreign_prefix(self):
        # Guards against colliding with other projects' sessions (e.g. yb/yb2).
        with self.assertRaisesRegex(RunnerError, "must start with the project prefix 'ex-'"):
            self.invoke_launch("--launch", "--tmux", "yb-oops")

    def test_launch_starts_new_named_session_in_repo(self):
        rc, out, calls = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        self.assertIn("launched: new tmux session 'ex-demo'", out)

        has_session = [c for c in calls if c[:2] == ["tmux", "has-session"]]
        self.assertEqual(has_session, [["tmux", "has-session", "-t", "=ex-demo"]])

        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]]
        self.assertEqual(len(new_session), 1)
        argv = new_session[0]
        self.assertEqual(argv[:8], [
            "tmux", "new-session", "-d", "-s", "ex-demo", "-c", str(self.repo), "--",
        ])
        # tmux now starts the capture wrapper; the exact Claude argv follows
        # its '--' separator (structure proven in TestStreamCapture).
        wrapper_cmd, claude_cmd = self.split_wrapper(argv)
        self.assertEqual(wrapper_cmd[0], sys.executable)
        self.assertEqual(wrapper_cmd[2], "--dest")
        self.assertEqual(claude_cmd[0], str(self.claude_bin))
        self.assertEqual(claude_cmd[1:5], ["--model", "claude-fable-5", "--effort", "high"])
        # Prompt payloads never ride the tmux command line: the brief slot
        # carries the placeholder, the task arrives on stdin.
        self.assertEqual(
            claude_cmd[claude_cmd.index("--append-system-prompt") + 1],
            runner.BRIEF_PLACEHOLDER,
        )
        self.assertEqual(claude_cmd[-1], "-p")
        self.assertNotIn(TASK_MD, argv)
        self.assertNotIn(PRODUCT, " ".join(argv))
        for flag in FORBIDDEN_FLAGS:
            self.assertNotIn(flag, claude_cmd)

    def test_launch_manifest_records_session(self):
        self.invoke_launch("--launch", "--tmux", "ex-demo")
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["mode"], "launch")
        self.assertEqual(manifest["status"], "launched")
        self.assertEqual(manifest["tmux_session"], "ex-demo")
        self.assertEqual(manifest["permission_mode"], "acceptEdits")
        self.assertIsNotNone(manifest["start_time"])
        # High-entropy run id: timestamp + project + random token.
        self.assertRegex(
            manifest["run_id"], r"^\d{8}T\d{6}Z-example-[0-9a-f]{12}$"
        )

    def test_launch_fails_if_session_name_exists(self):
        with self.assertRaisesRegex(RunnerError, "already exists"):
            self.invoke_launch(
                "--launch", "--tmux", "ex-demo",
                side_effect=fake_tmux_run(has_session_rc=0),
            )
        # No manifest is registered for a launch that never happened.
        self.assertEqual(list((self.state_dir / "runs").glob("*")) if
                         (self.state_dir / "runs").exists() else [], [])

    def test_existing_session_failure_spawns_nothing(self):
        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run(has_session_rc=0)(argv, **kwargs)

        out = io.StringIO()
        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"):
            with mock.patch.object(runner.subprocess, "run", side_effect=recording):
                with self.assertRaises(RunnerError):
                    runner.run(self.argv("--launch", "--tmux", "ex-demo"), out=out)
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]])
        # Pre-launch evidence was still printed before the refusal to launch.
        self.assertIn("actor: Claude Code, model claude-fable-5", out.getvalue())

    def test_launch_error_exits_2_via_main(self):
        stderr = io.StringIO()
        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"):
            with mock.patch.object(
                runner.subprocess, "run", side_effect=fake_tmux_run(has_session_rc=0)
            ):
                with mock.patch.object(sys, "stderr", stderr), \
                        mock.patch.object(sys, "stdout", io.StringIO()):
                    rc = runner.main(self.argv("--launch", "--tmux", "ex-demo"))
        self.assertEqual(rc, 2)
        self.assertIn("already exists", stderr.getvalue())


class TestBudgetPassThrough(RunnerFixture):
    """0.3.0b1: optional registry `max_budget_usd` becomes exactly one
    `--max-budget-usd <canonical>` Claude argument, is printed in the
    redacted summary, and lands as structural manifest metadata. Absent
    budget: no flag, truthful null."""

    def add_budget(self, raw="12.5"):
        self.registry.write_text(
            self.registry.read_text(encoding="utf-8")
            + f"max_budget_usd = {raw}\n",
            encoding="utf-8",
        )

    def test_build_command_emits_exactly_one_budget_flag(self):
        cmd = build_command(
            Path("/bin/claude"), "claude-fable-5", "high", "acceptEdits",
            "append", "0000-sid", max_budget_usd="12.5",
        )
        self.assertEqual(cmd.count("--max-budget-usd"), 1)
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "12.5")

    def test_build_command_without_budget_emits_no_flag(self):
        cmd = build_command(
            Path("/bin/claude"), "claude-fable-5", "high", "acceptEdits",
            "append", "0000-sid",
        )
        self.assertNotIn("--max-budget-usd", cmd)

    def test_dry_run_with_budget_flows_to_summary_command_and_manifest(self):
        self.add_budget("12.5")
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("max budget: 12.5 USD", out)
        manifest, path = self.read_manifest()
        self.assertEqual(manifest["max_budget_usd"], 12.5)
        redacted = manifest["command_redacted"]
        self.assertEqual(redacted.count("--max-budget-usd"), 1)
        self.assertEqual(redacted[redacted.index("--max-budget-usd") + 1],
                         "12.5")

    def test_integer_budget_uses_canonical_integer_form(self):
        self.add_budget("8")
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("max budget: 8 USD", out)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["max_budget_usd"], 8)
        redacted = manifest["command_redacted"]
        self.assertEqual(redacted[redacted.index("--max-budget-usd") + 1], "8")

    def test_absent_budget_is_recorded_truthfully_and_emits_no_flag(self):
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn("max budget: none configured", out)
        manifest, _ = self.read_manifest()
        self.assertIn("max_budget_usd", manifest)
        self.assertIsNone(manifest["max_budget_usd"])
        self.assertNotIn("--max-budget-usd", manifest["command_redacted"])

    def test_launch_command_carries_the_budget_flag_once(self):
        self.add_budget("12.5")
        rc, _, calls = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]][0]
        self.assertEqual(new_session.count("--max-budget-usd"), 1)
        self.assertEqual(
            new_session[new_session.index("--max-budget-usd") + 1], "12.5"
        )
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["max_budget_usd"], 12.5)

    def test_invalid_budget_is_refused_before_any_command_exists(self):
        self.add_budget("true")
        with self.assertRaisesRegex(runner.ConfigError, "max_budget_usd"):
            self.invoke()
        runs = self.state_dir / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])


class TestPayloadCommandLength(RunnerFixture):
    """0.3.0b1 verified-defect repair: a 7,745-byte task plus an 8,072-byte
    brief made `tmux new-session` fail with `command too long`. Prompt
    payloads now travel in run-scoped 0600 payload files delivered by the
    capture wrapper (brief via one placeholder substitution, task via
    stdin); the tmux command line stays short and payload-free regardless
    of task size."""

    # Pad the task so the once-read task text is exactly 7,745 bytes and
    # the rendered brief crosses 8,000 bytes — the reproduced failing
    # launch (`tmux: command too long`).
    GOAL_SENTENCE = (
        "Add a CSV export endpoint for the station table without changing auth."
    )

    def write_large_fixtures(self):
        profile = PROFILE_TOML.replace(
            "max_brief_bytes = 2048", "max_brief_bytes = 16384"
        ).replace(
            'allowed_roots = ["backend", "tests"]',
            'allowed_roots = ["backend", "tests", "docs", "examples", '
            '"scripts", "assets", "integration", "deployment"]',
        ).replace(
            PRODUCT,
            PRODUCT + " It also ships a long-form reporting pipeline and a "
            "station telemetry ingest service used by the export endpoint.",
        )
        self.profile_path.write_text(profile, encoding="utf-8")
        filler = "\n".join(
            f"- boundary item {i:02d}: " + "x" * 118 for i in range(48)
        )
        task = TASK_MD.replace("- no new dependencies",
                               "- no new dependencies\n" + filler)
        pad = 7745 - len(task.encode("utf-8")) - 1
        self.assertGreater(pad, 0)
        # Goal padding lands in the task AND the rendered brief.
        task = task.replace(
            self.GOAL_SENTENCE, self.GOAL_SENTENCE + " " + "y" * pad
        )
        self.assertEqual(len(task.encode("utf-8")), 7745)
        self.task_path.write_text(task, encoding="utf-8")
        return task

    def launch_argv(self, calls):
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]]
        self.assertEqual(len(new_session), 1)
        return new_session[0]

    def test_regression_large_task_and_brief_keep_tmux_command_short(self):
        task = self.write_large_fixtures()
        rc, out, calls = self.invoke_launch("--launch", "--tmux", "ex-big")
        self.assertEqual(rc, 0)
        argv = self.launch_argv(calls)
        total_bytes = sum(len(arg.encode("utf-8")) + 1 for arg in argv)
        self.assertLess(
            total_bytes, 4096,
            f"tmux command is {total_bytes} bytes; the 16KB-payload launch "
            "regression (`command too long`) is back",
        )
        joined = " ".join(argv)
        self.assertNotIn("boundary item 12", joined)
        self.assertNotIn(PRODUCT, joined)
        # The brief really crossed the reproduced threshold.
        manifest, _ = self.read_manifest()
        self.assertGreater(manifest["brief_bytes"], 8000)
        self.assertEqual(len(task.encode("utf-8")), 7745)

    def test_payload_files_hold_the_exact_scanned_bytes_privately(self):
        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        manifest, _ = self.read_manifest()
        run_dir = self.state_dir / "runs" / manifest["run_id"]
        task_payload = run_dir / "task.payload"
        brief_payload = run_dir / "brief.payload"
        self.assertEqual(manifest["task_payload_path"], str(task_payload))
        self.assertEqual(manifest["brief_payload_path"], str(brief_payload))
        self.assertEqual(task_payload.read_text(encoding="utf-8"), TASK_MD)
        self.assertEqual(
            runner.sha256_text(task_payload.read_text(encoding="utf-8")),
            manifest["task_sha256"],
        )
        self.assertEqual(
            runner.sha256_text(brief_payload.read_text(encoding="utf-8")),
            manifest["brief_sha256"],
        )
        for payload in (task_payload, brief_payload):
            self.assertEqual(
                stat.S_IMODE(os.stat(payload).st_mode), 0o600, payload
            )

    def test_claude_argv_carries_placeholder_and_stdin_task_only(self):
        rc, _, calls = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        argv = self.launch_argv(calls)
        sep = argv.index("--")  # tmux's own separator
        wrapper_cmd = argv[sep + 1:]
        claude_sep = len(wrapper_cmd) - 1 - wrapper_cmd[::-1].index("--")
        claude_cmd = wrapper_cmd[claude_sep + 1:]
        self.assertEqual(claude_cmd[0], str(self.claude_bin))
        # Brief: exactly one placeholder in the prompt-flag slot.
        self.assertEqual(claude_cmd.count(runner.BRIEF_PLACEHOLDER), 1)
        self.assertEqual(
            claude_cmd[claude_cmd.index("--append-system-prompt") + 1],
            runner.BRIEF_PLACEHOLDER,
        )
        # Task: `-p` print mode with NO inline prompt — stdin delivers it.
        self.assertEqual(claude_cmd[-1], "-p")
        self.assertNotIn(TASK_MD, claude_cmd)
        # Wrapper options name the payloads and their recorded hashes.
        manifest, _ = self.read_manifest()
        opts = wrapper_cmd[:claude_sep]
        for flag, value in (
            ("--brief-payload", manifest["brief_payload_path"]),
            ("--brief-sha256", manifest["brief_sha256"]),
            ("--task-payload", manifest["task_payload_path"]),
            ("--task-sha256", manifest["task_sha256"]),
        ):
            self.assertIn(flag, opts)
            self.assertEqual(opts[opts.index(flag) + 1], value)

    def test_payloads_exist_before_tmux_new_session(self):
        seen = {}

        def side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                run_dir = next((self.state_dir / "runs").iterdir())
                seen["names"] = sorted(p.name for p in run_dir.iterdir())
                seen["task"] = (run_dir / "task.payload").read_text("utf-8")
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess: {argv}")

        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo",
                                      side_effect=side)
        self.assertEqual(rc, 0)
        self.assertEqual(
            seen["names"], ["brief.payload", "manifest.json", "task.payload"]
        )
        self.assertEqual(seen["task"], TASK_MD)

    def test_dry_run_leaves_no_payload_material(self):
        rc, out, _ = self.invoke()
        self.assertEqual(rc, 0)
        manifest, path = self.read_manifest()
        run_dir = path.parent
        self.assertEqual([p.name for p in run_dir.iterdir()],
                         ["manifest.json"],
                         "a dry run must leave no payload files behind")
        # The manifest still describes the future payload paths truthfully.
        self.assertEqual(manifest["task_payload_path"],
                         str(run_dir / "task.payload"))
        self.assertEqual(manifest["brief_payload_path"],
                         str(run_dir / "brief.payload"))

    def test_payload_write_failure_fails_closed_before_tmux(self):
        real_write = runner.state.ReservedRun.write_private_file
        calls = []

        def failing_payload(reservation, name, data):
            raise runner.state.StateError("simulated payload write failure")

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with mock.patch.object(runner.state.ReservedRun, "write_private_file",
                               failing_payload), \
                mock.patch.object(runner.shutil, "which",
                                  return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=recording):
            with self.assertRaises((RunnerError, runner.state.StateError)):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]],
                         "tmux must not start without verified payloads")
        manifest, _ = self.read_manifest()
        self.assertIn(manifest["status"], ("pending", "failed"))
        self.assertNotEqual(manifest["status"], "launched")


class TestPayloadCreationTruthfulness(RunnerFixture):
    """Follow-up hardening: the manifest states payload REALITY, not intent.
    `payload_files_created` is False whenever the run-scoped 0600 payload
    files were not (both) created — every dry run, and every launch record
    written before or after a payload-write failure — and True only in
    manifest writes made after BOTH payload files were securely created."""

    def test_dry_run_manifest_records_payloads_not_created(self):
        rc, _, _ = self.invoke()
        self.assertEqual(rc, 0)
        manifest, path = self.read_manifest()
        self.assertIs(manifest["payload_files_created"], False)
        self.assertEqual([p.name for p in path.parent.iterdir()],
                         ["manifest.json"])

    def test_dry_run_flag_stays_deterministic(self):
        self.invoke()
        first, _ = self.read_manifest()
        self.invoke()
        second, _ = self.read_manifest()
        self.assertEqual(first, second)
        self.assertIs(first["payload_files_created"], False)

    def test_launched_manifest_records_payloads_created(self):
        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        manifest, path = self.read_manifest()
        self.assertEqual(manifest["status"], "launched")
        self.assertIs(manifest["payload_files_created"], True)
        self.assertTrue((path.parent / "brief.payload").is_file())
        self.assertTrue((path.parent / "task.payload").is_file())

    def test_pending_manifest_written_before_payloads_says_false(self):
        seen = {}
        real_write = runner.state.ReservedRun.write_private_file

        def observing(reservation, name, data):
            if "pending" not in seen:
                seen["pending"], _ = self.read_manifest()
            return real_write(reservation, name, data)

        with mock.patch.object(runner.state.ReservedRun,
                               "write_private_file", observing):
            rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        self.assertEqual(seen["pending"]["status"], "pending")
        self.assertIs(seen["pending"]["payload_files_created"], False)

    def test_tmux_failure_after_payload_creation_records_true(self):
        with self.assertRaisesRegex(RunnerError, "tmux new-session failed"):
            self.invoke_launch("--launch", "--tmux", "ex-demo",
                               side_effect=fake_tmux_run(new_session_rc=1))
        manifest, path = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")
        # Truthful: the payloads WERE created even though tmux failed.
        self.assertIs(manifest["payload_files_created"], True)
        self.assertTrue((path.parent / "brief.payload").is_file())
        self.assertTrue((path.parent / "task.payload").is_file())

    def test_payload_write_failure_keeps_flag_false(self):
        def failing(reservation, name, data):
            raise runner.state.StateError("simulated payload write failure")

        with mock.patch.object(runner.state.ReservedRun,
                               "write_private_file", failing), \
                mock.patch.object(runner.shutil, "which",
                                  return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=fake_tmux_run()):
            with self.assertRaises((RunnerError, runner.state.StateError)):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())
        manifest, _ = self.read_manifest()
        self.assertIn(manifest["status"], ("pending", "failed"))
        self.assertIs(manifest["payload_files_created"], False)

    def test_partial_payload_failure_keeps_flag_false(self):
        # One of two payload files written, the second fails: True would be
        # a lie ("the payload files were created"), so the flag stays False.
        real_write = runner.state.ReservedRun.write_private_file

        def second_fails(reservation, name, data):
            if name == runner.TASK_PAYLOAD_FILENAME:
                raise runner.state.StateError("simulated task payload failure")
            return real_write(reservation, name, data)

        with mock.patch.object(runner.state.ReservedRun,
                               "write_private_file", second_fails), \
                mock.patch.object(runner.shutil, "which",
                                  return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=fake_tmux_run()):
            with self.assertRaises((RunnerError, runner.state.StateError)):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())
        manifest, _ = self.read_manifest()
        self.assertIn(manifest["status"], ("pending", "failed"))
        self.assertIs(manifest["payload_files_created"], False)


class TestReadOnceInputs(RunnerFixture):
    """Blocker 1: task/profile are read exactly once; the scanned bytes are
    the launched bytes. Reproduces the reviewed safe-first/secret-second
    TOCTOU and proves it is impossible now."""

    def test_task_and_profile_read_exactly_once_no_toctou(self):
        # Fixture composed at runtime so this tracked file never contains a
        # credential-shaped literal (public readiness scan).
        secret_task = TASK_MD + "\napi_key = sk-" + "ant-injected0000000000\n"
        reads = {"task": 0, "profile": 0}
        real_read_text = Path.read_text

        def flaky_read_text(path, *a, **kw):
            if path.name == "task.md":
                reads["task"] += 1
                # Safe on the first (scanned) read, secret afterwards: any
                # second read would smuggle unscanned bytes into the command.
                return TASK_MD if reads["task"] == 1 else secret_task
            if path.name == "fable-5.toml":
                reads["profile"] += 1
                return PROFILE_TOML if reads["profile"] == 1 else PROFILE_TOML + "# mutated\n"
            return real_read_text(path, *a, **kw)

        with mock.patch.object(Path, "read_text", flaky_read_text):
            rc, out, calls = self.invoke_launch("--launch", "--tmux", "ex-demo")

        self.assertEqual(rc, 0)
        self.assertEqual(reads, {"task": 1, "profile": 1})
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]][0]
        self.assertNotIn("sk-" + "ant-injected", " ".join(new_session))
        manifest, _ = self.read_manifest()
        # The launched bytes ARE the once-scanned bytes: the run-scoped task
        # payload file (what Claude receives on stdin) holds exactly the
        # first-read text, and the recorded hash matches it.
        task_payload = Path(manifest["task_payload_path"])
        self.assertEqual(task_payload.read_text(encoding="utf-8"), TASK_MD)
        self.assertEqual(manifest["task_sha256"], runner.sha256_text(TASK_MD))
        self.assertEqual(manifest["profile_sha256"], runner.sha256_text(PROFILE_TOML))

    def test_dry_run_reads_task_exactly_once(self):
        reads = {"task": 0}
        real_read_text = Path.read_text

        def counting_read_text(path, *a, **kw):
            if path.name == "task.md":
                reads["task"] += 1
            return real_read_text(path, *a, **kw)

        with mock.patch.object(Path, "read_text", counting_read_text):
            rc, _, _ = self.invoke()
        self.assertEqual(rc, 0)
        self.assertEqual(reads["task"], 1)


class TestLaunchIdentity(RunnerFixture):
    """Blocker 2: unique launch run/session identity; collisions retry or
    fail, never overwrite."""

    U1 = uuid.UUID("11111111-1111-4111-8111-111111111111")
    U2 = uuid.UUID("22222222-2222-4222-8222-222222222222")
    U3 = uuid.UUID("33333333-3333-4333-8333-333333333333")
    FIXED_NOW = datetime.datetime(2026, 7, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)

    def fixed_clock(self):
        fake_dt = mock.Mock(wraps=datetime.datetime)
        fake_dt.now = mock.Mock(return_value=self.FIXED_NOW)
        return mock.patch.object(runner.datetime, "datetime", fake_dt)

    def taken_dir(self, token_uuid):
        return self.state_dir / "runs" / f"20260710T120000Z-example-{token_uuid.hex[:12]}"

    def test_identical_launches_never_share_identity(self):
        # Same second, same project, same task/profile: the reviewed code
        # produced identical run and session ids here.
        with self.fixed_clock():
            self.invoke_launch("--launch", "--tmux", "ex-one")
            self.invoke_launch("--launch", "--tmux", "ex-two")
        manifests = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((self.state_dir / "runs").glob("*/manifest.json"))
        ]
        self.assertEqual(len(manifests), 2)
        a, b = manifests
        self.assertNotEqual(a["run_id"], b["run_id"])
        self.assertNotEqual(a["session_id"], b["session_id"])
        self.assertNotEqual(
            a["expected_transcript_path"], b["expected_transcript_path"]
        )

    def test_session_id_is_independent_of_run_id(self):
        # uuid4 call order in the runner: session id first, then run tokens.
        with self.fixed_clock(), \
                mock.patch.object(runner.uuid, "uuid4",
                                  side_effect=[self.U3, self.U1]):
            self.invoke_launch("--launch", "--tmux", "ex-demo")
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["run_id"],
                         f"20260710T120000Z-example-{self.U1.hex[:12]}")
        self.assertEqual(manifest["session_id"], str(self.U3))

    def test_run_dir_collision_retries_with_fresh_id(self):
        taken = self.taken_dir(self.U1)
        taken.mkdir(parents=True)
        (taken / "manifest.json").write_text('{"owner": "first"}', encoding="utf-8")

        with self.fixed_clock(), \
                mock.patch.object(runner.uuid, "uuid4",
                                  side_effect=[self.U3, self.U1, self.U2]):
            rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")

        self.assertEqual(rc, 0)
        # The colliding run's manifest was never overwritten.
        self.assertEqual(
            (taken / "manifest.json").read_text(encoding="utf-8"),
            '{"owner": "first"}',
        )
        fresh = json.loads(
            (self.taken_dir(self.U2) / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(fresh["status"], "launched")
        self.assertEqual(fresh["session_id"], str(self.U3))

    def test_exhausted_collisions_fail_without_overwrite_or_tmux(self):
        taken = self.taken_dir(self.U1)
        taken.mkdir(parents=True)
        (taken / "manifest.json").write_text('{"owner": "first"}', encoding="utf-8")

        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with self.fixed_clock(), \
                mock.patch.object(runner.uuid, "uuid4",
                                  side_effect=[self.U3, self.U1, self.U1, self.U1]), \
                mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=recording):
            with self.assertRaisesRegex(RunnerError, "unique run directory"):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"), out=io.StringIO())

        self.assertEqual(
            (taken / "manifest.json").read_text(encoding="utf-8"),
            '{"owner": "first"}',
        )
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]])

    def test_dry_run_identity_stays_deterministic(self):
        self.invoke()
        first, _ = self.read_manifest()
        self.invoke()
        second, _ = self.read_manifest()
        self.assertEqual(first, second)
        self.assertTrue(first["run_id"].startswith("dryrun-example-"))


class TestLaunchStateOrdering(RunnerFixture):
    """Blocker 3: state is reserved and persisted before tmux starts."""

    def test_pending_manifest_exists_before_tmux_new_session(self):
        seen = {}

        def side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                manifests = list((self.state_dir / "runs").glob("*/manifest.json"))
                seen["at_launch"] = [
                    json.loads(m.read_text(encoding="utf-8")) for m in manifests
                ]
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess: {argv}")

        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo", side_effect=side)
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen["at_launch"]), 1)
        pending = seen["at_launch"][0]
        self.assertEqual(pending["status"], "pending")
        # The pre-launch record already identifies the actor and session.
        self.assertEqual(pending["model"], "claude-fable-5")
        self.assertEqual(pending["tmux_session"], "ex-demo")
        self.assertTrue(pending["session_id"])
        final, _ = self.read_manifest()
        self.assertEqual(final["status"], "launched")

    def test_tmux_failure_records_failed_without_claiming_success(self):
        out = io.StringIO()
        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=fake_tmux_run(new_session_rc=1)):
            with self.assertRaisesRegex(RunnerError, "tmux new-session failed"):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"), out=out)
        self.assertNotIn("launched: new tmux session", out.getvalue())
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")

    def test_state_failure_prevents_tmux_launch(self):
        # The state dir path is a file: reservation must fail BEFORE tmux.
        self.state_dir.write_text("blocked", encoding="utf-8")
        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=recording):
            with self.assertRaises(runner.state.StateError):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"), out=io.StringIO())
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]])

    def test_state_failure_is_handled_cleanly_by_main(self):
        self.state_dir.write_text("blocked", encoding="utf-8")
        stderr = io.StringIO()
        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=fake_tmux_run()), \
                mock.patch.object(sys, "stderr", stderr), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            rc = runner.main(self.argv("--launch", "--tmux", "ex-demo"))
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run: error:", stderr.getvalue())

    def test_post_launch_update_failure_keeps_pending_record(self):
        real_write = runner.state.ReservedRun.write_manifest

        def failing_update(reservation, manifest):
            if manifest.get("status") == "launched":
                raise runner.state.StateError("simulated disk failure")
            return real_write(reservation, manifest)

        with mock.patch.object(runner.state.ReservedRun, "write_manifest",
                               failing_update), \
                mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=fake_tmux_run()):
            with self.assertRaisesRegex(RunnerError, "pending"):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"), out=io.StringIO())

        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "pending")
        self.assertEqual(manifest["model"], "claude-fable-5")
        self.assertEqual(manifest["tmux_session"], "ex-demo")
        self.assertTrue(manifest["session_id"])


def vanish_at(stage):
    """subprocess.run stand-in: the tmux binary disappears between the
    which() preflight and the given tmux call (FileNotFoundError)."""

    def side(argv, **kwargs):
        if argv[0] == "git":
            return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
        if argv[:2] == ["tmux", "has-session"]:
            if stage == "has-session":
                raise FileNotFoundError(2, "No such file or directory: 'tmux'")
            return mock.Mock(returncode=1, stdout="", stderr="")
        if argv[:2] == ["tmux", "new-session"]:
            if stage == "new-session":
                raise FileNotFoundError(2, "No such file or directory: 'tmux'")
            return mock.Mock(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess in launch test: {argv}")

    return side


class TestTmuxDisappearance(RunnerFixture):
    """tmux vanishing between which() and subprocess.run is a handled
    RunnerError with truthful state, never a raw OSError traceback."""

    def test_vanish_at_has_session_is_runner_error_and_creates_no_state(self):
        with self.assertRaisesRegex(RunnerError, "has-session"):
            self.invoke_launch("--launch", "--tmux", "ex-demo",
                               side_effect=vanish_at("has-session"))
        # The refusal happened before any run was reserved.
        runs = self.state_dir / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])

    def test_vanish_at_new_session_records_failed(self):
        with self.assertRaisesRegex(RunnerError, "new-session"):
            self.invoke_launch("--launch", "--tmux", "ex-demo",
                               side_effect=vanish_at("new-session"))
        # The already-persisted pending manifest was updated to a truthful
        # 'failed'; the run never claims to have launched.
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual(manifest["tmux_session"], "ex-demo")

    def test_vanish_exits_2_via_main_without_traceback(self):
        for stage in ("has-session", "new-session"):
            stderr = io.StringIO()
            with mock.patch.object(runner.shutil, "which",
                                   return_value="/usr/bin/tmux"), \
                    mock.patch.object(runner.subprocess, "run",
                                      side_effect=vanish_at(stage)), \
                    mock.patch.object(sys, "stderr", stderr), \
                    mock.patch.object(sys, "stdout", io.StringIO()):
                rc = runner.main(self.argv("--launch", "--tmux", "ex-demo"))
            self.assertEqual(rc, 2, stage)
            self.assertIn("fable-session run: error:", stderr.getvalue())


def deny_at(stage):
    """subprocess.run stand-in: the given tmux call fails with
    PermissionError (e.g. tmux binary made non-executable mid-flight)."""

    def side(argv, **kwargs):
        if argv[0] == "git":
            return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
        if argv[:2] == ["tmux", "has-session"]:
            if stage == "has-session":
                raise PermissionError(13, "Permission denied: 'tmux'")
            return mock.Mock(returncode=1, stdout="", stderr="")
        if argv[:2] == ["tmux", "new-session"]:
            if stage == "new-session":
                raise PermissionError(13, "Permission denied: 'tmux'")
            return mock.Mock(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess in launch test: {argv}")

    return side


class TestTmuxDiscoveryErrors(RunnerFixture):
    """V3 BLOCK 4: tmux discovery/open/start OSErrors are handled
    RunnerErrors with truthful launch state, never raw tracebacks."""

    WHICH_ERRORS = (
        PermissionError(13, "Permission denied: PATH entry"),
        OSError(5, "Input/output error"),
    )

    def test_which_error_is_runner_error_and_reserves_nothing(self):
        for exc in self.WHICH_ERRORS:
            calls = []

            def recording(argv, **kwargs):
                calls.append(list(argv))
                return fake_git_run(argv, **kwargs)

            with mock.patch.object(runner.shutil, "which", side_effect=exc), \
                    mock.patch.object(runner.subprocess, "run",
                                      side_effect=recording):
                with self.assertRaisesRegex(RunnerError, "tmux",
                                            msg=repr(exc)):
                    runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                               out=io.StringIO())
            # No tmux subprocess ran and no run state was reserved.
            self.assertFalse([c for c in calls if c[0] == "tmux"])
            runs = self.state_dir / "runs"
            self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])

    def test_which_error_exits_2_via_main_without_traceback(self):
        stderr = io.StringIO()
        with mock.patch.object(runner.shutil, "which",
                               side_effect=PermissionError(13, "denied")), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=fake_git_run), \
                mock.patch.object(sys, "stderr", stderr), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            rc = runner.main(self.argv("--launch", "--tmux", "ex-demo"))
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run: error:", stderr.getvalue())

    def test_denied_has_session_is_runner_error_and_reserves_nothing(self):
        with self.assertRaisesRegex(RunnerError, "has-session"):
            self.invoke_launch("--launch", "--tmux", "ex-demo",
                               side_effect=deny_at("has-session"))
        runs = self.state_dir / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])

    def test_denied_new_session_records_failed(self):
        with self.assertRaisesRegex(RunnerError, "new-session"):
            self.invoke_launch("--launch", "--tmux", "ex-demo",
                               side_effect=deny_at("new-session"))
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual(manifest["tmux_session"], "ex-demo")

    def test_denied_tmux_exits_2_via_main_without_traceback(self):
        for stage in ("has-session", "new-session"):
            stderr = io.StringIO()
            with mock.patch.object(runner.shutil, "which",
                                   return_value="/usr/bin/tmux"), \
                    mock.patch.object(runner.subprocess, "run",
                                      side_effect=deny_at(stage)), \
                    mock.patch.object(sys, "stderr", stderr), \
                    mock.patch.object(sys, "stdout", io.StringIO()):
                rc = runner.main(self.argv("--launch", "--tmux", "ex-demo"))
            self.assertEqual(rc, 2, stage)
            self.assertIn("fable-session run: error:", stderr.getvalue())


class TestContainmentErrorsViaMain(RunnerFixture):
    """V3 BLOCK 3 (end to end): a resolve() failure inside config containment
    checks exits 2 via main() with a handled message, never a traceback."""

    def test_profile_resolve_error_exits_2_via_main(self):
        real_resolve = Path.resolve

        def racing(path, *args, **kwargs):
            if path == self.profile_path:
                raise PermissionError(13, "Permission denied")
            return real_resolve(path, *args, **kwargs)

        stderr = io.StringIO()
        with mock.patch.object(Path, "resolve", racing), \
                mock.patch.object(sys, "stderr", stderr), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            rc = runner.main(self.argv())
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run: error:", stderr.getvalue())
        self.assertIn("cannot resolve", stderr.getvalue())


class TestStateContainmentAtLaunch(RunnerFixture):
    """A symlinked <state>/runs root refuses every flow before anything is
    written outside or any tmux session starts."""

    def symlink_runs_root(self):
        outside = self.base / "outside"
        outside.mkdir()
        self.state_dir.mkdir()
        (self.state_dir / "runs").symlink_to(outside)
        return outside

    def test_symlinked_runs_root_refuses_launch_before_tmux(self):
        outside = self.symlink_runs_root()
        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=recording):
            with self.assertRaisesRegex(runner.state.StateError,
                                        "symlinked runs roots"):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]])
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_runs_root_refuses_dry_run_manifest(self):
        outside = self.symlink_runs_root()
        with self.assertRaisesRegex(runner.state.StateError,
                                    "symlinked runs roots"):
            self.invoke()
        self.assertEqual(list(outside.iterdir()), [])


class TestTmuxNameValidation(RunnerFixture):
    """Also-fix: the full tmux session name is strictly validated."""

    def test_hostile_full_names_rejected(self):
        hostile = (
            "ex-a:b",       # ':' is tmux target syntax
            "ex-a.b",       # '.' is tmux target syntax
            "ex a",
            "ex-a\nb",
            "ex-a\x1bb",
            "ex-" + "x" * 80,
            "ex-ø",
            # Python's '$' anchor matches before one final newline; fullmatch
            # must reject trailing whitespace/control characters too.
            "ex-a\n",
            "ex-a\r",
            "ex-a\t",
            "ex-a ",
            "ex-a\x0b",
        )
        for bad in hostile:
            with self.assertRaisesRegex(RunnerError, "session name", msg=repr(bad)):
                self.invoke_launch("--launch", "--tmux", bad)
        # None of the refused names left any run state behind.
        runs = self.state_dir / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])


class TestManifestIdentityBinding(RunnerFixture):
    """V5 BLOCK: pending and final manifests bind to the SAME reserved run
    inode. The reviewed flow was two independent path-based calls —
    reserve_run() closed every FD and write_manifest() re-traversed
    state/runs/run-id — so a run directory replaced between them received
    the manifest. The runner now holds one owned state.ReservedRun from
    before the pending write through the tmux attempt, the final status
    update, and cleanup; the path-based manifest API no longer exists, so
    the split flow cannot regress."""

    RUN_DIR_RE = re.compile(r"\d{8}T\d{6}Z-example-[0-9a-f]{12}")

    def record_state_opens(self):
        """Patch the state module's os.open to record run-directory opens
        (O_DIRECTORY entries matching the launch run-id shape) and the
        dir_fd of every manifest temp-file creation."""
        real_open = os.open
        record = {"run_dir_opens": [], "tmp_dirfds": []}

        def recording_open(path, flags, *args, **kwargs):
            name = os.fspath(path)
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_DIRECTORY and self.RUN_DIR_RE.fullmatch(name):
                record["run_dir_opens"].append(fd)
            if kwargs.get("dir_fd") is not None and name.endswith(".tmp"):
                record["tmp_dirfds"].append(kwargs["dir_fd"])
            return fd

        return mock.patch.object(runner.state.os, "open", recording_open), record

    def test_legacy_path_based_manifest_api_is_gone(self):
        # A public write_manifest(run_id, ..., state_dir) would let launch
        # code reopen the run by path after reservation — the exact split
        # flow the reviewer broke. It must not exist.
        self.assertFalse(hasattr(runner.state, "write_manifest"))

    def test_launch_writes_pending_and_final_through_one_reservation_fd(self):
        patch, record = self.record_state_opens()
        with patch:
            rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        self.assertEqual(len(record["run_dir_opens"]), 1,
                         "the run directory must be opened exactly once, "
                         "at reservation — never re-opened by path")
        fd = record["run_dir_opens"][0]
        self.assertEqual(record["tmp_dirfds"], [fd, fd],
                         "pending and launched writes must both use the "
                         "held reservation FD")
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "launched")

    def test_tmux_failure_writes_failed_through_the_same_reservation_fd(self):
        patch, record = self.record_state_opens()
        with patch:
            with self.assertRaisesRegex(RunnerError, "tmux new-session failed"):
                self.invoke_launch("--launch", "--tmux", "ex-demo",
                                   side_effect=fake_tmux_run(new_session_rc=1))
        self.assertEqual(len(record["run_dir_opens"]), 1)
        fd = record["run_dir_opens"][0]
        self.assertEqual(record["tmp_dirfds"], [fd, fd],
                         "the truthful 'failed' update must use the same "
                         "held reservation FD as the pending write")
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")

    def test_planted_replacement_before_pending_gets_no_manifest_no_tmux(self):
        # Reviewer reproduction at runner level: the reserved (empty) run
        # directory is replaced with a planted real directory between
        # reservation and the pending write. The pending write must fail
        # closed, tmux must never start, and the planted directory must
        # stay empty.
        real_reserve = runner._reserve_launch_run

        def sabotaged_reserve(project_name, stamp, state_dir):
            reservation = real_reserve(project_name, stamp, state_dir)
            run_path = self.state_dir / "runs" / reservation.run_id
            run_path.rmdir()
            planted = self.base / "planted"
            planted.mkdir()
            planted.rename(run_path)
            return reservation

        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with mock.patch.object(runner, "_reserve_launch_run",
                               sabotaged_reserve), \
                mock.patch.object(runner.shutil, "which",
                                  return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run",
                                  side_effect=recording):
            with self.assertRaisesRegex(runner.state.StateError, "unlinked"):
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())

        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]],
                         "tmux must not start after a failed pending write")
        run_dirs = list((self.state_dir / "runs").iterdir())
        self.assertEqual(len(run_dirs), 1)
        self.assertEqual(list(run_dirs[0].iterdir()), [],
                         "the planted replacement received a manifest")

    def test_run_swap_between_pending_and_final_never_lands_in_replacement(self):
        # The run directory is replaced while tmux starts (after pending,
        # before the launched update). The final update follows the reserved
        # inode into the moved directory; the replacement gets nothing.
        moved = self.base / "moved-run"

        def swapping_side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                run_dir = next((self.state_dir / "runs").iterdir())
                run_dir.rename(moved)
                run_dir.mkdir()  # planted real replacement at the run path
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess: {argv}")

        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo",
                                      side_effect=swapping_side)
        self.assertEqual(rc, 0)
        replacement = next((self.state_dir / "runs").iterdir())
        self.assertEqual(list(replacement.iterdir()), [],
                         "the replacement inode received the final update")
        final = json.loads((moved / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(final["status"], "launched")

    def test_launch_lifecycle_has_no_fd_delta(self):
        before = sorted(os.listdir("/proc/self/fd"))
        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)
        # The tmux-failure path must also close the reservation.
        with self.assertRaises(RunnerError):
            self.invoke_launch("--launch", "--tmux", "ex-two",
                               side_effect=fake_tmux_run(new_session_rc=1))
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)

    def test_dry_run_writes_through_held_fd_and_leaks_no_fd(self):
        before = sorted(os.listdir("/proc/self/fd"))
        dry_opens, tmp_dirfds = [], []
        real_open = os.open

        def recording_open(path, flags, *args, **kwargs):
            name = os.fspath(path)
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_DIRECTORY and name.startswith("dryrun-"):
                dry_opens.append(fd)
            if kwargs.get("dir_fd") is not None and name.endswith(".tmp"):
                tmp_dirfds.append(kwargs["dir_fd"])
            return fd

        with mock.patch.object(runner.state.os, "open", recording_open):
            rc, _, calls = self.invoke()
        self.assertEqual(rc, 0)
        # One bounded dry-run reservation lifetime: one verified open, one
        # write through that FD, no tmux, no leaked FD.
        self.assertEqual(len(dry_opens), 1)
        self.assertEqual(tmp_dirfds, [dry_opens[0]])
        self.assertTrue(all(argv[0] == "git" for argv in calls), calls)
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)


class TestPublishDurabilityUncertainty(RunnerFixture):
    """V6 BLOCKER: when the run-directory fsync fails AFTER a manifest was
    atomically published (state.StateCommitUncertain), the runner must state
    the real situation — which manifest is visible, whether tmux is running —
    and must never fall back to the pre-publish story that the old pending
    record (or no manifest) remains. Errors stay free of prompt/brief/task
    contents."""

    TASK_MARKER = "CSV export endpoint"  # distinctive task-body text

    def assert_no_payload_leak(self, message):
        self.assertNotIn(PRODUCT, message)
        self.assertNotIn(self.TASK_MARKER, message)
        self.assertNotIn("## Goal", message)

    @staticmethod
    def dir_fsync_eio(active=None):
        """fsync stand-in: EIO for directory FDs (the post-publish run-dir
        sync) whenever ``active`` — a mutable [bool] gate, default always —
        is set; payload-file fsyncs stay real."""
        real_fsync = os.fsync

        def fsync(fd):
            armed = active is None or active[0]
            if armed and stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "Input/output error")
            return real_fsync(fd)

        return fsync

    def test_launched_uncertainty_names_running_tmux_and_visible_manifest(self):
        # The pending publish succeeds; the injected EIO arms once tmux
        # new-session has actually run, so only the 'launched' publish hits
        # the post-publish fsync failure.
        armed = [False]

        def side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                armed[0] = True
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess in launch test: {argv}")

        before_fds = sorted(os.listdir("/proc/self/fd"))
        with mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio(armed)):
            with self.assertRaises(RunnerError) as ctx:
                self.invoke_launch("--launch", "--tmux", "ex-demo",
                                   side_effect=side)
        msg = str(ctx.exception)
        self.assertIn("tmux session 'ex-demo' is running", msg)
        self.assertIn("launched", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("visible", msg)
        self.assertIn("unconfirmed", msg)
        # The launched manifest is the record now; never claim pending.
        self.assertNotIn("pending", msg)
        self.assert_no_payload_leak(msg)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "launched")
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_launched_uncertainty_after_rename_reports_bound_inode_not_path(self):
        # V7 BLOCKER (combined reproduction): between the pending publish
        # and the launched publish, the run directory is renamed away and
        # an empty real replacement is planted at the reservation-time
        # path. The launched publish still lands in the moved original
        # through the held FD, its run-dir fsync fails with EIO, and the
        # error must report the bound (dev, ino) plus stale-display-path
        # semantics — never that the manifest at the old path is visible.
        armed = [False]
        moved = self.base / "moved-run"
        identity = {}

        def side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                (run_dir,) = (self.state_dir / "runs").iterdir()
                st = os.stat(run_dir)
                identity["dev"], identity["ino"] = st.st_dev, st.st_ino
                identity["old"] = run_dir
                run_dir.rename(moved)
                run_dir.mkdir()  # planted replacement at the old path
                armed[0] = True
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess in launch test: {argv}")

        before_fds = sorted(os.listdir("/proc/self/fd"))
        with mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio(armed)):
            with self.assertRaises(RunnerError) as ctx:
                self.invoke_launch("--launch", "--tmux", "ex-demo",
                                   side_effect=side)
        msg = str(ctx.exception)
        old_run = identity["old"]
        # Real tmux state stays accurate; the manifest followed the bound
        # inode: nothing at the claimed path, launched in the moved dir,
        # the planted replacement untouched.
        self.assertIn("tmux session 'ex-demo' is running", msg)
        self.assertFalse((old_run / "manifest.json").exists())
        self.assertEqual(list(old_run.iterdir()), [])
        manifest = json.loads((moved / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["status"], "launched")
        self.assertEqual(
            sorted(p.name for p in moved.iterdir()),
            ["brief.payload", "manifest.json", "task.payload"],
        )
        # The message reports the bound identity and labels the old path
        # as display-only, never as the manifest's current location.
        self.assertIn("bound run-directory inode", msg)
        self.assertIn(f"dev={identity['dev']}", msg)
        self.assertIn(f"ino={identity['ino']}", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("unconfirmed", msg)
        self.assertIn("reservation-time display path", msg)
        self.assertIn("may no longer resolve", msg)
        self.assertNotIn("currently visible", msg)
        self.assertNotIn(f"manifest at {old_run / 'manifest.json'} was", msg)
        self.assertNotIn(f"visible at {old_run / 'manifest.json'}", msg)
        self.assertNotIn("pending", msg)
        self.assert_no_payload_leak(msg)
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before_fds)

    def test_pending_uncertainty_refuses_launch_without_denying_manifest(self):
        # The very first (pending) publish is durability-uncertain: no tmux
        # session may start, and the error must say the pending manifest was
        # published and is visible — not that nothing was written.
        calls = []

        def recording(argv, **kwargs):
            calls.append(list(argv))
            return fake_tmux_run()(argv, **kwargs)

        with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/tmux"), \
                mock.patch.object(runner.subprocess, "run", side_effect=recording), \
                mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio()):
            with self.assertRaises(RunnerError) as ctx:
                runner.run(self.argv("--launch", "--tmux", "ex-demo"),
                           out=io.StringIO())
        self.assertFalse([c for c in calls if c[:2] == ["tmux", "new-session"]])
        msg = str(ctx.exception)
        self.assertIn("no tmux session was started", msg)
        self.assertIn("pending manifest", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("visible", msg)
        self.assertIn("unconfirmed", msg)
        self.assert_no_payload_leak(msg)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "pending")

    def test_tmux_failure_plus_failed_status_uncertainty_reports_both(self):
        # tmux new-session fails, then the 'failed' status publish is
        # durability-uncertain: the combined error preserves the original
        # tmux failure (message and cause) and truthfully reports the
        # published-but-unsynced 'failed' manifest.
        armed = [False]

        def side(argv, **kwargs):
            if argv[0] == "git":
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")
            if argv[:2] == ["tmux", "has-session"]:
                return mock.Mock(returncode=1, stdout="", stderr="")
            if argv[:2] == ["tmux", "new-session"]:
                armed[0] = True
                return mock.Mock(returncode=1, stdout="", stderr="boom")
            raise AssertionError(f"unexpected subprocess in launch test: {argv}")

        with mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio(armed)):
            with self.assertRaises(RunnerError) as ctx:
                self.invoke_launch("--launch", "--tmux", "ex-demo",
                                   side_effect=side)
        msg = str(ctx.exception)
        self.assertIn("tmux new-session failed", msg)
        self.assertIn("'failed' manifest", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("visible", msg)
        self.assertIn("unconfirmed", msg)
        self.assert_no_payload_leak(msg)
        self.assertIsInstance(ctx.exception.__cause__, RunnerError)
        self.assertIn("tmux new-session failed", str(ctx.exception.__cause__))
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "failed")

    def test_tmux_failure_plus_plain_failed_status_error_keeps_pending(self):
        # Contrast case: the 'failed' status write dies BEFORE publish —
        # best-effort swallow stays truthful because the pending manifest
        # really is still the record and the original tmux error surfaces.
        real_write = runner.state.ReservedRun.write_manifest

        def failing_failed_update(reservation, manifest):
            if manifest.get("status") == "failed":
                raise runner.state.StateError("simulated pre-publish failure")
            return real_write(reservation, manifest)

        with mock.patch.object(runner.state.ReservedRun, "write_manifest",
                               failing_failed_update):
            with self.assertRaisesRegex(RunnerError, "tmux new-session failed"):
                self.invoke_launch("--launch", "--tmux", "ex-demo",
                                   side_effect=fake_tmux_run(new_session_rc=1))
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "pending")

    def test_dry_run_uncertainty_reports_published_and_nothing_launched(self):
        with mock.patch.object(runner.subprocess, "run", side_effect=fake_git_run), \
                mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio()):
            with self.assertRaises(RunnerError) as ctx:
                runner.run(self.argv(), out=io.StringIO())
        msg = str(ctx.exception)
        self.assertIn("dry run launched nothing", msg)
        self.assertIn("atomically published", msg)
        self.assertIn("visible", msg)
        self.assertIn("unconfirmed", msg)
        self.assert_no_payload_leak(msg)
        manifest, _ = self.read_manifest()
        self.assertEqual(manifest["status"], "dry-run")

    def test_uncertainty_exits_2_via_main_without_traceback(self):
        stderr = io.StringIO()
        with mock.patch.object(runner.subprocess, "run", side_effect=fake_git_run), \
                mock.patch.object(runner.state.os, "fsync", self.dir_fsync_eio()), \
                mock.patch.object(sys, "stderr", stderr), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            rc = runner.main(self.argv())
        self.assertEqual(rc, 2)
        self.assertIn("fable-session run: error:", stderr.getvalue())
        self.assertIn("unconfirmed", stderr.getvalue())


class TestStreamCapture(RunnerFixture):
    """Task 8 root-cause fix: every launched lane gets a private structured
    stream JSONL carrying Claude's top-level terminal ``result``, produced
    by a shell-free capture wrapper, and the manifest points the watchdog /
    model audit at that stream — never at Claude's native session JSONL,
    which cannot prove terminal completion."""

    def launch_tmux_argv(self, calls):
        new_session = [c for c in calls if c[:2] == ["tmux", "new-session"]]
        self.assertEqual(len(new_session), 1)
        return new_session[0]

    def test_command_includes_stream_flags_exactly_once(self):
        cmd = build_command(
            Path("/bin/claude"), "claude-fable-5", "high", "acceptEdits",
            "append", "0000-sid",
        )
        self.assertEqual(cmd.count("--output-format"), 1)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertEqual(cmd.count("--verbose"), 1)
        # No partial-message streaming: nothing has proven it necessary.
        self.assertNotIn("--include-partial-messages", cmd)

    def test_tmux_starts_capture_wrapper_shell_free(self):
        rc, _, calls = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        argv = self.launch_tmux_argv(calls)
        wrapper_cmd, claude_cmd = self.split_wrapper(argv)
        manifest, _ = self.read_manifest()
        wrapper_path = runner.capture_wrapper_path()
        self.assertTrue(wrapper_path.is_file(), wrapper_path)
        self.assertEqual(wrapper_cmd[0], sys.executable)
        self.assertEqual(wrapper_cmd[1], str(wrapper_path))
        self.assertEqual(wrapper_cmd[2], "--dest")
        self.assertEqual(wrapper_cmd[3], manifest["expected_transcript_path"])
        self.assertEqual(claude_cmd[0], str(self.claude_bin))
        # The Claude argv passes through exactly once with its stream flags.
        self.assertEqual(claude_cmd.count("--output-format"), 1)
        self.assertEqual(claude_cmd.count("--verbose"), 1)
        # Shell-free by construction: no shell binary, no `-c`, no pipeline
        # or redirection tokens, no tee anywhere in the launched argv.
        for token in ("sh", "bash", "dash", "zsh", "-c", "tee", "|", ">", ">>"):
            self.assertNotIn(token, wrapper_cmd)

    def test_manifest_separates_stream_from_native_transcript(self):
        self.invoke_launch("--launch", "--tmux", "ex-demo")
        manifest, _ = self.read_manifest()
        stream = Path(manifest["expected_transcript_path"])
        native = Path(manifest["native_transcript_path"])
        self.assertNotEqual(stream, native)
        # The stream is run-scoped, inside this run's state directory.
        self.assertEqual(
            stream,
            self.state_dir / "runs" / manifest["run_id"] / "stream.jsonl",
        )
        # The native Claude session JSONL is preserved for diagnosis.
        self.assertIn("/.claude/projects/", str(native))
        self.assertTrue(native.name == f"{manifest['session_id']}.jsonl")
        # Launch itself never creates the stream: the wrapper owns creation
        # (exclusive, 0600) once tmux actually runs it.
        self.assertFalse(stream.exists())

    def test_dry_run_describes_stream_but_creates_no_transcript(self):
        rc, out, calls = self.invoke()
        self.assertEqual(rc, 0)
        manifest, _ = self.read_manifest()
        stream = Path(manifest["expected_transcript_path"])
        self.assertEqual(stream.name, "stream.jsonl")
        self.assertEqual(
            stream, self.state_dir / "runs" / manifest["run_id"] / "stream.jsonl"
        )
        self.assertTrue(
            manifest["native_transcript_path"].endswith(
                f"{manifest['session_id']}.jsonl"
            )
        )
        self.assertFalse(stream.exists(), "dry run created a stream file")
        self.assertTrue(all(argv[0] == "git" for argv in calls), calls)
        # Determinism is preserved: identical inputs, identical manifests.
        self.invoke()
        second, _ = self.read_manifest()
        self.assertEqual(manifest, second)

    def test_capture_command_is_recorded_redacted(self):
        rc, out, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        manifest, path = self.read_manifest()
        capture_redacted = manifest["capture_command_redacted"]
        joined = " ".join(capture_redacted)
        # The brief slot is recorded as its hash/size token; the task is
        # referenced only by its payload path and full sha256.
        self.assertIn("<brief sha256=", joined)
        self.assertIn("--task-payload", capture_redacted)
        self.assertIn(manifest["task_sha256"], capture_redacted)
        self.assertIn("--brief-sha256", capture_redacted)
        self.assertIn(manifest["brief_sha256"], capture_redacted)
        manifest_text = path.read_text(encoding="utf-8")
        for leak in (PRODUCT, "CSV export endpoint", "no new dependencies"):
            self.assertNotIn(leak, out)
            self.assertNotIn(leak, manifest_text)

    def test_expected_transcript_path_feeds_model_audit_and_watchdog(self):
        rc, _, _ = self.invoke_launch("--launch", "--tmux", "ex-demo")
        self.assertEqual(rc, 0)
        manifest, manifest_path = self.read_manifest()
        stream = Path(manifest["expected_transcript_path"])
        # Never write outside the test state dir: under the old defect this
        # path pointed at the real ~/.claude native transcript.
        self.assertIn(str(self.state_dir), str(stream))
        sid = manifest["session_id"]
        stream.write_text(
            json.dumps({
                "type": "assistant",
                "session_id": sid,
                "message": {
                    "id": "msg_01",
                    "model": "claude-fable-5",
                    "content": [{"type": "text", "text": "done"}],
                },
            }) + "\n" + json.dumps({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "free text",
                "stop_reason": "end_turn",
                "session_id": sid,
            }) + "\n",
            encoding="utf-8",
        )
        audit_out = io.StringIO()
        with contextlib.redirect_stdout(audit_out):
            audit_rc = model_audit.main(["--manifest", str(manifest_path)])
        self.assertEqual(audit_rc, 0, audit_out.getvalue())
        self.assertIn("verdict: PURE", audit_out.getvalue())

        wd_out, wd_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(wd_out), \
                contextlib.redirect_stderr(wd_err):
            wd_rc = watchdog.main(
                ["--manifest", str(manifest_path), "--once"]
            )
        self.assertEqual(wd_rc, 0, wd_err.getvalue())
        events = [
            json.loads(line) for line in wd_out.getvalue().splitlines() if line
        ]
        self.assertIn("completed", [e["event"] for e in events])


if __name__ == "__main__":
    unittest.main()
