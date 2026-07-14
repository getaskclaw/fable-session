"""Migration contract: the project is `fable-session` / `fable_session`.

Pins the fixed user decisions of the rename release, updated for the
0.3.0b1 public beta:

- import package `fable_session` at PEP 440 version 0.3.0b1; the old
  `claude_context_tools` import package is gone from the tree;
- distribution `fable-session == 0.3.0b1`, licensed MIT: metadata says MIT
  and the standard MIT `LICENSE` file exists (the old placeholder wording
  must never come back — see tests/test_mit_release.py);
- exactly one canonical console command `fable-session`, and never, under
  any name or value, `fs`. The three deprecated 0.1 compatibility aliases
  (`claude-context-run`, `claude-context-audit-models`,
  `claude-session-watchdog`) were retained for exactly one migration
  release (0.2.x) and are REMOVED in this post-0.2 release — no console
  entry, no `legacy_main`;
- default config/state paths under `~/.config/fable-session` and
  `~/.local/state/fable-session`; the old `claude-context` directories are
  never read or adopted implicitly;
- manifests written by the runner identify the tool as `fable-session`;
- audit and watchdog still accept an OLD-schema manifest (tool string
  `claude-context-run 0.1.0`) when explicitly pointed at one — manifest
  compatibility outlives the alias commands.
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

# The one-migration-release aliases are gone: exactly one console command.
EXPECTED_SCRIPTS = {
    "fable-session": "fable_session.cli:main",
}

REMOVED_ALIASES = (
    "claude-context-run",
    "claude-context-audit-models",
    "claude-session-watchdog",
)

SID = "33333333-3333-4333-8333-333333333333"


def pyproject():
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


class TestImportPackage(unittest.TestCase):
    def test_fable_session_imports_at_0_3_0b1(self):
        fable_session = importlib.import_module("fable_session")
        self.assertEqual(fable_session.__version__, "0.3.0b1")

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
        # PEP 440 beta version; the GitHub prerelease tag is v0.3.0-beta.1.
        self.assertEqual(data["project"]["version"], "0.3.0b1")

    def test_license_is_mit_with_a_license_file(self):
        # The license decision is resolved: MIT. 0.3.0b1 metadata uses the
        # current SPDX expression form (PEP 639) and the standard MIT text
        # ships as LICENSE (full contract: tests/test_mit_release.py).
        data = pyproject()
        self.assertEqual(data["project"]["license"], "MIT")
        self.assertEqual(data["project"]["license-files"], ["LICENSE"])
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


class TestLegacyAliasesRemoved(unittest.TestCase):
    """0.3.0b1 removes the three deprecated 0.1 compatibility console
    aliases scheduled for exactly one migration release (0.2.x): no console
    entry points, no `legacy_main` delegates. Old-manifest READING
    compatibility stays (TestOldManifestCompatibility)."""

    def test_no_legacy_console_scripts_in_pyproject(self):
        scripts = pyproject()["project"]["scripts"]
        self.assertEqual(scripts, EXPECTED_SCRIPTS)
        for alias in REMOVED_ALIASES:
            self.assertNotIn(alias, scripts)

    def test_no_legacy_main_delegates_remain(self):
        for module_name in ("runner", "model_audit", "watchdog"):
            module = importlib.import_module(f"fable_session.{module_name}")
            self.assertFalse(
                hasattr(module, "legacy_main"),
                f"fable_session.{module_name}.legacy_main must be removed",
            )
            self.assertFalse(hasattr(module, "LEGACY_PROG"))

    def test_canonical_help_no_longer_advertises_deprecated_aliases(self):
        for module_name in ("runner", "model_audit", "watchdog"):
            module = importlib.import_module(f"fable_session.{module_name}")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                try:
                    module.main(["--help"])
                except SystemExit:
                    pass
            self.assertNotIn("deprecated compatibility alias", out.getvalue())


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

    def test_manifest_without_payload_created_flag_is_still_accepted(self):
        # Backward compatibility for the 0.3.0b1 follow-up field: manifests
        # written before `payload_files_created` existed carry no such key
        # and must stay fully readable — nothing keys off it.
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertNotIn("payload_files_created", data)
        model_audit = importlib.import_module("fable_session.model_audit")
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                model_audit.main(["--manifest", str(self.manifest)]), 0
            )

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
