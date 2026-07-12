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


class TestCiWorkflow(unittest.TestCase):
    def test_workflow_parses_and_covers_the_gates(self):
        path = REPO / ".github" / "workflows" / "ci.yml"
        self.assertTrue(path.is_file(), ".github/workflows/ci.yml is missing")
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertIn("jobs", data)
        text = path.read_text(encoding="utf-8")
        self.assertIn('"3.12"', text)
        for gate in ("compileall", "unittest", "public_readiness_check",
                     "fable-session"):
            self.assertIn(gate, text, f"CI must run: {gate}")
        # No invented ownership: the workflow must not hardcode a repo URL.
        self.assertNotIn("github.com/", text)


if __name__ == "__main__":
    unittest.main()
