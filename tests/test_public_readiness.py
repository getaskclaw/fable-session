"""Public-readiness contract for the CURRENT tracked tree.

Two layers, both deterministic and offline:

- an inline scan of every git-tracked file for internal identifiers. The
  needles are composed from fragments so this test can hunt them without
  ever containing them; there are NO exemptions for these;
- the standalone checker (`tests/public_readiness_check.py`, also run by
  CI) must exist and exit 0 on the tracked tree.

Plus the guardrail files of the migration release: the rewritten README
notices, SECURITY.md without an invented contact, the public-release
checklist that keeps release blocked, and a parseable CI workflow.

History is out of scope here by design: the readiness check covers the
current tree only. Old history still contains the removed internal
references and must never be pushed publicly (PUBLIC_RELEASE_CHECKLIST.md).
"""

import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Internal identifiers, composed so this file never contains them literally.
INTERNAL_NEEDLES = [
    "compute" + "box",          # internal host user/home
    "b" + "deeper",             # internal project name
    "aq" + "ua",                # internal project name
    "yr" + "1s",                # internal VPS lane name
    "26" + "427",               # internal host number
    "26" + "425",               # internal host number
    "26" + "430",               # internal host number
    "/26" + "07",               # internal work-area directory (slash-anchored:
                                # bare 2607 collides with 2026-07 date stamps)
    "tail" + "744929",          # internal tailnet name
    "CLAUDE_CONTEXT" + "_TOOLS_PLAN",  # private plan path
    "CCT_" + "CRITICAL_AUDIT",  # private gate artifact
    "CCT_" + "PATH_HARDENING",  # private gate artifact
]


def tracked_files():
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True,
        check=True,
    ).stdout
    return [REPO / name for name in out.split("\0") if name]


class TestNoInternalIdentifiersInTrackedTree(unittest.TestCase):
    def test_tracked_files_are_scrubbed(self):
        hits = []
        for path in tracked_files():
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            lowered = text.lower()
            for needle in INTERNAL_NEEDLES:
                if needle.lower() in lowered:
                    hits.append(f"{path.relative_to(REPO)}: contains {needle!r}")
        self.assertEqual(hits, [], "internal identifiers in tracked files:\n"
                         + "\n".join(hits))


class TestReadinessChecker(unittest.TestCase):
    def test_checker_exists_and_passes_on_the_tracked_tree(self):
        checker = REPO / "tests" / "public_readiness_check.py"
        self.assertTrue(checker.is_file(),
                        "tests/public_readiness_check.py is missing")
        proc = subprocess.run(
            [sys.executable, str(checker)], cwd=REPO,
            capture_output=True, text=True,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"readiness check failed:\n{proc.stdout}\n{proc.stderr}",
        )


# --- credential guard: negative cases ---------------------------------------

# One synthetic sample per pattern class the checker must catch. Every value
# is composed from fragments at runtime so this tracked file never contains
# a credential-shaped literal itself.
CREDENTIAL_SAMPLES = {
    "aws-access-key-id": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "github-classic-pat": "gh" + "p_" + "A" * 36,
    "github-fine-grained-pat": "github" + "_pat_" + "0" * 24,
    "anthropic-style-key": "sk-" + "ant-" + "a" * 12,
    "pem-private-key": "-----BEGIN" + " RSA PRIVATE KEY-----",
    "password-assignment": "passw" + "ord = " + "hunter2value",
}

# The five files the checker once exempted wholesale from the credential
# scan (the max review proved a planted token in any of them passed), plus
# README.md as the never-exempt control.
FORMERLY_EXEMPT = (
    "src/fable_session/config.py",
    "tests/test_config.py",
    "tests/test_brief.py",
    "tests/test_capture.py",
    "tests/test_runner.py",
)


class TestCredentialGuardNegativeCases(unittest.TestCase):
    """A credential-shaped literal planted in ANY tracked file — above all
    in every file the checker formerly exempted wholesale — must be reported
    by check_tree_text. Runs against a disposable git tree built from the
    CURRENT working-tree files so nothing here ever touches the real repo.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="fs-readiness-neg-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.repo = Path(cls.tmp.name) / "tree"
        for name in cls.real_tracked_names():
            src = REPO / name
            dst = cls.repo / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        subprocess.run(["git", "init", "-q", str(cls.repo)], check=True)
        subprocess.run(["git", "-C", str(cls.repo), "add", "-A"], check=True)
        spec = importlib.util.spec_from_file_location(
            "public_readiness_check_under_test",
            REPO / "tests" / "public_readiness_check.py",
        )
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    @staticmethod
    def real_tracked_names():
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=REPO, capture_output=True,
            text=True, check=True,
        ).stdout
        return [name for name in out.split("\0") if name]

    def scan(self):
        findings = []
        original = self.checker.REPO
        self.checker.REPO = self.repo
        try:
            self.checker.check_tree_text(findings)
        finally:
            self.checker.REPO = original
        return findings

    def plant(self, name, text):
        path = self.repo / name
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        path.write_bytes(original + text.encode("utf-8"))

    def test_clean_copy_has_no_findings(self):
        self.assertEqual(self.scan(), [])

    def test_every_pattern_class_in_every_formerly_exempt_file_fails(self):
        for name in FORMERLY_EXEMPT + ("README.md",):
            for label, sample in CREDENTIAL_SAMPLES.items():
                with self.subTest(file=name, pattern=label):
                    self.plant(name, f"\n# {sample}\n")
                    findings = self.scan()
                    self.doCleanups()  # restore before asserting
                    credential_hits = [
                        finding for finding in findings
                        if finding.startswith(f"{name}: credential-shaped")
                    ]
                    self.assertTrue(
                        credential_hits,
                        f"{label} planted in {name} was not reported; "
                        f"findings: {findings}",
                    )

    def test_checker_has_no_whole_file_credential_exemptions(self):
        # The scan must be behaviorally exemption-free (proved above) AND
        # the whole-file mechanism itself must stay deleted.
        self.assertFalse(
            hasattr(self.checker, "CREDENTIAL_EXEMPT"),
            "whole-file credential exemptions must never come back",
        )

    def test_credential_patterns_cover_all_six_classes(self):
        # Neutering guard: CREDENTIAL_RES = () (or dropping any class)
        # fails here even before the plant tests do.
        for label, sample in CREDENTIAL_SAMPLES.items():
            with self.subTest(pattern=label):
                planted = f"# {sample}"
                self.assertTrue(
                    any(p.search(planted) for p in self.checker.CREDENTIAL_RES),
                    f"no checker pattern matches the {label} sample",
                )

    def test_actions_permission_grants_are_not_credentials(self):
        # The release workflow legitimately declares `id-token: write`;
        # a permission-grant keyword is not a credential value...
        self.plant("README.md", "\npermissions:\n  id-" + "token: write\n")
        findings = self.scan()
        self.doCleanups()
        self.assertEqual(
            [f for f in findings if "credential-shaped" in f], [],
        )
        # ...but any other value after the same key still fails the scan.
        # (Composed so this tracked file never contains the shape itself.)
        self.plant("README.md", "\nid-tok" + "en: hunter2value\n")
        findings = self.scan()
        self.doCleanups()
        self.assertTrue(
            [f for f in findings
             if f.startswith("README.md: credential-shaped")],
            f"real token assignment not reported; findings: {findings}",
        )

    def test_internal_identifier_scan_is_independent(self):
        # Internal-identifier findings never had exemptions and must not
        # depend on the credential layer.
        needle = "compute" + "box"
        self.plant("tests/test_runner.py", f"\n# {needle}\n")
        findings = self.scan()
        self.doCleanups()
        self.assertTrue(
            [f for f in findings if "internal identifier" in f],
            f"internal identifier not reported; findings: {findings}",
        )

    def test_undecodable_tracked_file_is_skipped_not_fatal(self):
        # Unchanged, documented behavior: undecodable bytes mean nothing
        # textual to leak-scan (hardening it is out of scope here).
        path = self.repo / "README.md"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        path.write_bytes(original + b"\xff\xfe# not utf-8\n")
        self.assertEqual(self.scan(), [])


class TestReadmeNotices(unittest.TestCase):
    def read(self):
        return (REPO / "README.md").read_text(encoding="utf-8")

    def test_readme_leads_with_the_new_name(self):
        self.assertTrue(self.read().lstrip().startswith("# fable-session"))

    def test_unaffiliated_notice_is_obvious(self):
        text = self.read()
        self.assertIn("Unofficial", text)
        self.assertIn("not affiliated with Anthropic", text)

    def test_does_not_bypass_safeguards_is_obvious(self):
        self.assertIn("does not bypass safeguards", self.read().lower()
                      .replace("**", ""))

    def test_examples_use_only_the_canonical_cli(self):
        # New docs use `fable-session run|audit|watch`; the legacy names may
        # appear only in the migration/deprecation section.
        text = self.read()
        self.assertIn("fable-session run", text)
        self.assertIn("fable-session audit", text)
        self.assertIn("fable-session watch", text)


class TestPublicBetaDocs(unittest.TestCase):
    """0.3.0b1 README/SECURITY contract: real installation guidance, honest
    prerequisites and platform claims, budget/usage documentation, the
    prerelease tag name, the updated payload privacy contract, and the
    completed alias removal."""

    def read(self, name="README.md"):
        return (REPO / name).read_text(encoding="utf-8")

    def test_readme_has_an_installation_section(self):
        text = self.read()
        self.assertIn("## Install", text)
        self.assertIn("pipx install fable-session", text)
        self.assertIn("uv tool install fable-session", text)
        self.assertIn("pip install fable-session", text)

    def test_readme_lists_prerequisites_and_the_tested_combination(self):
        text = self.read()
        self.assertIn("Python 3.12", text)
        self.assertIn("tmux", text)
        self.assertIn("Claude Code", text)
        self.assertIn("Claude Code 2.1.208", text)
        self.assertIn("Linux", text)
        # No unsupported cross-platform claims.
        for banned in ("Windows", "macOS", "works everywhere"):
            self.assertNotIn(banned, text)

    def test_readme_documents_budget_pass_through(self):
        text = self.read()
        self.assertIn("max_budget_usd", text)
        self.assertIn("--max-budget-usd", text)

    def test_readme_documents_usage_reporting(self):
        text = self.read()
        self.assertIn("total_cost_usd", text)
        self.assertIn("modelUsage", text)

    def test_readme_names_the_prerelease_tag(self):
        text = self.read()
        self.assertIn("0.3.0b1", text)
        self.assertIn("v0.3.0-beta.1", text)

    def test_readme_privacy_contract_matches_the_payload_mechanism(self):
        text = self.read()
        # The command-line visibility warning stays prominent and truthful:
        # the brief remains inspectable on the Claude process, the task
        # travels via stdin from a run-scoped 0600 payload file.
        self.assertIn("same-host process inspection", text)
        self.assertIn("stdin", text)
        self.assertIn("payload", text)
        self.assertIn("0600", text)
        # The repaired defect is documented, not hidden.
        self.assertIn("command too long", text)
        # The old claim that payloads ride the tmux command line is gone.
        self.assertNotIn("deliberately deferred", text)

    def test_readme_says_the_aliases_are_removed(self):
        text = self.read()
        self.assertIn("claude-context-run", text)  # migration table stays
        self.assertNotIn("will be removed in the release after 0.2.0", text)
        self.assertNotIn("remain installed", text)
        flat_text = " ".join(text.lower().split())
        self.assertIn("removed in 0.3.0b1", flat_text)

    def test_security_supports_the_0_3_line(self):
        text = self.read("SECURITY.md")
        self.assertIn("0.3.x", text)
        self.assertNotIn("(0.2.x)", text)


class TestSecurityPolicy(unittest.TestCase):
    def test_security_md_uses_github_private_reporting_and_no_contact(self):
        path = REPO / "SECURITY.md"
        self.assertTrue(path.is_file(), "SECURITY.md is missing")
        text = path.read_text(encoding="utf-8")
        self.assertIn("private vulnerability reporting", text.lower())
        self.assertIsNone(
            re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text),
            "SECURITY.md must not invent an email/contact address",
        )


class TestPublicReleaseChecklist(unittest.TestCase):
    def test_checklist_blocks_release_on_the_known_blockers(self):
        path = REPO / "PUBLIC_RELEASE_CHECKLIST.md"
        self.assertTrue(path.is_file(), "PUBLIC_RELEASE_CHECKLIST.md is missing")
        text = path.read_text(encoding="utf-8").lower()
        for phrase in (
            "license",          # resolved MIT — the entry must stay documented
            "history",          # old history holds removed internal references
            "export",           # clean-history export/review not complete
            "owner",            # owner/URLs resolved — must stay documented
            "remote",           # this checkout configures no remote to it
            "visibility",       # repo must stay private until release
            "private",          # the official PRIVATE repository exists
        ):
            self.assertIn(phrase, text, f"checklist must cover: {phrase}")
        self.assertIn("blocked", text)


# Verified action pins (tag SHAs), with their friendly versions. These are
# fixed decisions: drift is a finding, not a new choice.
PINNED_CHECKOUT = "actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5"
PINNED_SETUP_PYTHON = (
    "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065"
)
PINNED_UPLOAD_ARTIFACT = (
    "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
)
PINNED_ATTEST = (
    "actions/attest-build-provenance@43d14bc2b83dec42d39ecae14e916627a18bb661"
)
PINNED_GH_RELEASE = (
    "softprops/action-gh-release@3bb12739c298aeb8a4eeaf626c5b8d85266b0e65"
)


class TestCiWorkflow(unittest.TestCase):
    def read(self):
        path = REPO / ".github" / "workflows" / "ci.yml"
        self.assertTrue(path.is_file(), ".github/workflows/ci.yml is missing")
        return path.read_text(encoding="utf-8")

    def test_workflow_parses_and_covers_the_gates(self):
        import yaml

        text = self.read()
        data = yaml.safe_load(text)
        self.assertIsInstance(data, dict)
        self.assertIn("jobs", data)
        self.assertIn('"3.12"', text)
        for gate in ("compileall", "unittest", "public_readiness_check",
                     "full_history_readiness_check", "offline_install_smoke",
                     "fable-session", "-m build", "git diff --check"):
            self.assertIn(gate, text, f"CI must run: {gate}")
        # No invented ownership: the workflow must not hardcode a repo URL.
        self.assertNotIn("github.com/", text)

    def test_actions_are_pinned_to_the_verified_tag_shas(self):
        text = self.read()
        self.assertIn(PINNED_CHECKOUT, text)
        self.assertIn(PINNED_SETUP_PYTHON, text)
        # No floating tags anywhere.
        self.assertNotIn("actions/checkout@v", text)
        self.assertNotIn("actions/setup-python@v", text)

    def test_full_history_scan_gets_full_depth(self):
        # A shallow default checkout would silently reduce the full-history
        # scan to one commit.
        self.assertIn("fetch-depth: 0", self.read())

    def test_offline_smoke_uses_a_preseeded_wheelhouse_not_the_index(self):
        text = self.read()
        self.assertIn("FABLE_SESSION_WHEELHOUSE", text)
        # The wheelhouse is prepared in a separate earlier step; the smoke
        # itself must not be handed an index.
        smoke_lines = [line for line in text.splitlines()
                       if "offline_install_smoke" in line]
        self.assertTrue(smoke_lines)
        for line in smoke_lines:
            self.assertNotIn("--index-url", line)

    def test_wheel_install_smokes_the_installed_cli(self):
        text = self.read()
        self.assertIn("dist/*.whl", text)
        self.assertIn("fable-session --version", text)


class TestPrereleaseWorkflow(unittest.TestCase):
    """Tag-triggered prerelease: build wheel/sdist, run the release gates,
    publish SHA256SUMS + a GitHub prerelease, and attest provenance with
    GitHub artifact attestation — never an invented maintainer signing key.
    PyPI stays out of scope."""

    def read(self):
        path = REPO / ".github" / "workflows" / "release.yml"
        self.assertTrue(path.is_file(),
                        ".github/workflows/release.yml is missing")
        return path.read_text(encoding="utf-8")

    def test_workflow_parses_and_triggers_on_version_tags(self):
        import yaml

        text = self.read()
        data = yaml.safe_load(text)
        self.assertIsInstance(data, dict)
        trigger = data.get("on") or data.get(True)
        self.assertIn("push", trigger)
        self.assertTrue(
            any(tag.startswith("v") for tag in trigger["push"]["tags"])
        )

    def test_actions_are_pinned_to_the_verified_tag_shas(self):
        text = self.read()
        for pin in (PINNED_CHECKOUT, PINNED_SETUP_PYTHON,
                    PINNED_UPLOAD_ARTIFACT, PINNED_ATTEST,
                    PINNED_GH_RELEASE):
            self.assertIn(pin, text)
        for floating in ("actions/checkout@v", "actions/setup-python@v",
                         "actions/upload-artifact@v",
                         "attest-build-provenance@v",
                         "action-gh-release@v"):
            self.assertNotIn(floating, text)

    def test_release_gates_run_before_publishing(self):
        text = self.read()
        for gate in ("compileall", "unittest", "public_readiness_check",
                     "full_history_readiness_check", "offline_install_smoke",
                     "-m build"):
            self.assertIn(gate, text, f"release workflow must run: {gate}")

    def test_prerelease_with_checksums_and_attestation_no_signing_key(self):
        import yaml

        text = self.read()
        self.assertIn("prerelease: true", text)
        self.assertIn("SHA256SUMS", text)
        self.assertIn("attestations: write", text)
        self.assertIn("id-token: write", text)
        lowered = text.lower()
        for banned in ("gpg", "signing key", "secret_key", "minisign",
                       "sigstore-python"):
            self.assertNotIn(banned, lowered)
        # yaml parse sanity for permissions
        data = yaml.safe_load(text)
        self.assertEqual(data["permissions"]["attestations"], "write")

    def test_pypi_publication_stays_out_of_scope(self):
        lowered = self.read().lower()
        for banned in ("pypi", "twine", "gh-action-pypi-publish"):
            self.assertNotIn(banned, lowered)
        self.assertNotIn("github.com/", self.read())


if __name__ == "__main__":
    unittest.main()
