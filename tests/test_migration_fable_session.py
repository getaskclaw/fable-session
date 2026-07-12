"""Migration contract: the project is `fable-session` / `fable_session`.

Pins the fixed user decisions of the rename release:

- import package `fable_session` at version 0.2.0; the old
  `claude_context_tools` import package is gone from the tree;
- distribution `fable-session == 0.2.0`, licensed MIT: metadata says MIT
  and the standard MIT `LICENSE` file exists (the old placeholder wording
  must never come back — see tests/test_mit_release.py);
- exactly one canonical console command `fable-session` plus the three
  documented deprecated aliases, and never, under any name or value, `fs`;
- default config/state paths under `~/.config/fable-session` and
  `~/.local/state/fable-session`; the old `claude-context` directories are
  never read or adopted implicitly;
- manifests written by the runner identify the tool as `fable-session`;
- audit and watchdog still accept an OLD-schema manifest (tool string
  `claude-context-run 0.1.0`) when explicitly pointed at one.
"""

import contextlib
import importlib
import io
import json
import sys
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

EXPECTED_SCRIPTS = {
    "fable-session": "fable_session.cli:main",
    # One migration release of documented deprecated compatibility aliases.
    "claude-context-run": "fable_session.runner:legacy_main",
    "claude-context-audit-models": "fable_session.model_audit:legacy_main",
    "claude-session-watchdog": "fable_session.watchdog:legacy_main",
}

SID = "33333333-3333-4333-8333-333333333333"


def pyproject():
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


class TestImportPackage(unittest.TestCase):
    def test_fable_session_imports_at_0_2_0(self):
        fable_session = importlib.import_module("fable_session")
        self.assertEqual(fable_session.__version__, "0.2.0")

    def test_old_import_package_is_gone(self):
        self.assertFalse(
            (SRC / "claude_context_tools").exists(),
            "src/claude_context_tools must be renamed away, not left behind",
        )
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("claude_context_tools")

    def test_all_modules_import_under_the_new_name(self):
        for name in ("brief", "capture", "cli", "config", "jsonl",
                     "model_audit", "runner", "state", "watchdog"):
            importlib.import_module(f"fable_session.{name}")

    def test_template_is_fable_session_package_data(self):
        import importlib.resources

        resource = importlib.resources.files("fable_session").joinpath(
            "templates", "bounded-worker.md"
        )
        self.assertTrue(resource.is_file())


class TestDistributionMetadata(unittest.TestCase):
    def test_distribution_name_and_version(self):
        data = pyproject()
        self.assertEqual(data["project"]["name"], "fable-session")
        self.assertEqual(data["project"]["version"], "0.2.0")

    def test_license_is_mit_with_a_license_file(self):
        # The license decision is resolved: MIT. Metadata uses the
        # setuptools-68-compatible table form and the standard MIT text
        # ships as LICENSE (full contract: tests/test_mit_release.py).
        data = pyproject()
        self.assertEqual(data["project"]["license"], {"text": "MIT"})
        self.assertTrue((REPO / "LICENSE").is_file(), "LICENSE must exist")
        for name in ("LICENSE.md", "LICENSE.txt", "COPYING"):
            self.assertFalse((REPO / name).exists(),
                             f"{name} must not exist beside LICENSE")

    def test_console_scripts_are_exactly_the_canonical_and_legacy_set(self):
        self.assertEqual(pyproject()["project"]["scripts"], EXPECTED_SCRIPTS)

    def test_no_fs_console_script_ever(self):
        scripts = pyproject()["project"]["scripts"]
        self.assertNotIn("fs", scripts)
        for name in scripts:
            self.assertNotEqual(name.strip(), "fs")

    def test_package_data_declared_for_fable_session(self):
        data = pyproject()
        self.assertEqual(
            data["tool"]["setuptools"]["package-data"],
            {"fable_session": ["templates/*.md"]},
        )


class TestDefaultPaths(unittest.TestCase):
    def test_default_registry_path_is_fable_session(self):
        config = importlib.import_module("fable_session.config")
        self.assertEqual(
            config.DEFAULT_REGISTRY_PATH,
            Path.home() / ".config" / "fable-session" / "projects.toml",
        )

    def test_default_state_dir_is_fable_session(self):
        state = importlib.import_module("fable_session.state")
        self.assertEqual(
            state.DEFAULT_STATE_DIR,
            Path.home() / ".local" / "state" / "fable-session",
        )

    def test_no_module_mentions_the_old_default_directories(self):
        # The old ~/.config/claude-context and ~/.local/state/claude-context
        # are never read, adopted, or mutated; migration is explicit and
        # documented in the README.
        for path in sorted((SRC / "fable_session").glob("*.py")):
            self.assertNotIn(
                ".config/claude-context", path.read_text(encoding="utf-8"),
                f"{path.name} still points at the old config directory",
            )


class TestManifestToolIdentity(unittest.TestCase):
    def test_dry_run_manifest_identifies_fable_session(self):
        runner = importlib.import_module("fable_session.runner")
        fable_session = importlib.import_module("fable_session")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            (repo / "agent-context" / "profiles").mkdir(parents=True)
            (repo / "agent-context/profiles/fable-5.toml").write_text(
                textwrap.dedent(
                    """\
                    version = 1
                    product = "Synthetic fixture product."
                    context_mode = "append"
                    max_brief_bytes = 2048
                    allowed_roots = ["src"]
                    """
                ),
                encoding="utf-8",
            )
            task = base / "task.md"
            task.write_text(
                textwrap.dedent(
                    """\
                    # Task: synthetic migration fixture

                    ## Goal
                    Prove the manifest tool identity.

                    ## Checks
                    - none

                    ## Boundaries
                    - none

                    ## Report
                    - none
                    """
                ),
                encoding="utf-8",
            )
            claude_bin = base / "claude"
            claude_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            claude_bin.chmod(0o755)
            registry = base / "projects.toml"
            registry.write_text(
                textwrap.dedent(
                    f"""\
                    [project.example]
                    repo = "{repo}"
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
            state_dir = base / "state"

            def fake_git(argv, **kwargs):
                assert argv[0] == "git", f"unexpected subprocess: {argv}"
                return mock.Mock(returncode=0, stdout="feat/example\n", stderr="")

            out = io.StringIO()
            with mock.patch.object(runner.subprocess, "run", side_effect=fake_git):
                rc = runner.run(
                    [
                        "--project", "example",
                        "--task", str(task),
                        "--registry", str(registry),
                        "--state-dir", str(state_dir),
                        "--claude-bin", str(claude_bin),
                        "--dry-run",
                    ],
                    out=out,
                )
            self.assertEqual(rc, 0)
            manifests = list(state_dir.glob("runs/*/manifest.json"))
            self.assertEqual(len(manifests), 1)
            manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
            self.assertEqual(
                manifest["tool"], f"fable-session {fable_session.__version__}"
            )


class TestLegacyAliases(unittest.TestCase):
    """The three old console names survive one migration release as
    documented deprecated aliases delegating to the renamed implementation,
    with their old prog names and error prefixes intact."""

    def run_legacy(self, module_name, argv):
        module = importlib.import_module(f"fable_session.{module_name}")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = module.legacy_main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_legacy_help_keeps_old_names_and_says_deprecated(self):
        for module_name, old_name in (
            ("runner", "claude-context-run"),
            ("model_audit", "claude-context-audit-models"),
            ("watchdog", "claude-session-watchdog"),
        ):
            rc, out, err = self.run_legacy(module_name, ["--help"])
            self.assertEqual(rc, 0, f"{old_name} --help must exit 0")
            self.assertIn(old_name, out)
            self.assertIn("deprecated", out.lower())
            self.assertIn("fable-session", out)

    def test_legacy_error_prefixes_are_preserved(self):
        rc, out, err = self.run_legacy(
            "model_audit", ["--transcript", "relative.jsonl",
                            "--requested-model", "claude-fable-5"]
        )
        self.assertEqual(rc, 2)
        self.assertIn("claude-context-audit-models: error:", err)

        rc, out, err = self.run_legacy(
            "watchdog", ["--manifest", "relative.json", "--once"]
        )
        self.assertEqual(rc, 2)
        self.assertIn("claude-session-watchdog: error:", err)

        rc, out, err = self.run_legacy(
            "runner", ["--project", "example", "--task", "relative.md"]
        )
        self.assertEqual(rc, 2)
        self.assertIn("claude-context-run: error:", err)


class TestOldManifestCompatibility(unittest.TestCase):
    """Audit and watchdog, explicitly pointed at an OLD-schema manifest
    written by claude-context-run 0.1.0, still read it: nothing keys off the
    new tool string."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.transcript = self.base / f"{SID}.jsonl"
        self.transcript.write_text(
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
        self.manifest = self.base / "manifest.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "tool": "claude-context-run 0.1.0",
                    "run_id": "20260101T000000Z-example-abcdef123456",
                    "model": "claude-fable-5",
                    "session_id": SID,
                    "expected_transcript_path": str(self.transcript),
                    "tmux_session": None,
                }
            ),
            encoding="utf-8",
        )

    def test_audit_reads_old_manifest(self):
        model_audit = importlib.import_module("fable_session.model_audit")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = model_audit.main(["--manifest", str(self.manifest)])
        self.assertEqual(rc, 0, f"expected PURE on old manifest; stderr={err.getvalue()}")
        self.assertIn("verdict: PURE", out.getvalue())

    def test_watchdog_reads_old_manifest(self):
        watchdog = importlib.import_module("fable_session.watchdog")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = watchdog.main(["--manifest", str(self.manifest), "--once"])
        self.assertEqual(rc, 0, f"expected clean once-scan; stderr={err.getvalue()}")
        events = [json.loads(line) for line in out.getvalue().splitlines() if line]
        self.assertEqual([ev["event"] for ev in events], ["completed"])


if __name__ == "__main__":
    unittest.main()
