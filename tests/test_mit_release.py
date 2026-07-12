"""MIT release contract for the CURRENT tracked tree.

Pins the resolved license decision and the official public location:

- `LICENSE` is the standard MIT license with the exact copyright line
  `Copyright (c) 2026 AskClaw contributors` — no invented corporation,
  personal legal name, email, or contact address;
- `pyproject.toml` metadata says MIT (setuptools-68-compatible
  `license = { text = "MIT" }`) and carries the exact official project
  URLs at https://github.com/getaskclaw/fable-session;
- README, PUBLIC_RELEASE_CHECKLIST.md, and SECURITY.md truthfully identify
  MIT, the official repository URL, and GitHub private vulnerability
  reporting — the official PRIVATE repository exists and is reserved for
  the independently reviewed clean-history root (nothing pushed), so the
  docs must neither claim it is still uncreated, nor claim it is
  public/published, nor pin its transient momentary state (empty /
  commitless / zero-ref claims would be falsified by the approved
  clean-root push), and SECURITY must not claim the private-reporting
  channel was verified enabled;
- the readiness checker (tests/public_readiness_check.py) fails the tree
  if any of the above regresses: LICENSE absent or non-MIT, metadata
  reverted to the old placeholder, official URLs drifting, or the docs
  reintroducing the resolved license blocker;
- the existing-history warning stays: the OLD git history is still dirty
  and must never be pushed publicly. Resolving the license changes none
  of that.

Stale-wording needles are composed from fragments so this file never
contains them literally (the checker scans every tracked file).
"""

import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

OFFICIAL_URL = "https://github.com/getaskclaw/fable-session"
EXPECTED_URLS = {
    "Homepage": OFFICIAL_URL,
    "Repository": OFFICIAL_URL,
    "Issues": OFFICIAL_URL + "/issues",
}
COPYRIGHT_LINE = "Copyright (c) 2026 AskClaw contributors"

EXPECTED_SCRIPTS = {
    "fable-session": "fable_session.cli:main",
    "claude-context-run": "fable_session.runner:legacy_main",
    "claude-context-audit-models": "fable_session.model_audit:legacy_main",
    "claude-session-watchdog": "fable_session.watchdog:legacy_main",
}

# Composed: the resolved-blocker words must never appear literally in any
# tracked file, including this one.
STALE_PLACEHOLDER = "Propri" + "etary"
STALE_BLOCKER_WORD = "undec" + "ided"

# The official repository now exists (private; nothing pushed). Stale
# wording claiming it is uncreated — and SECURITY conditioning its
# reporting channel on a future publication — is composed from fragments so
# no tracked file ever contains it literally. Docs wrap lines, so needle
# scans run on whitespace-normalized text (see flat()).
STALE_UNCREATED_NEEDLES = (
    "not been " + "created",
    "not yet " + "created",
    "not " + "created yet",
)
STALE_FUTURE_PUBLICATION = "once the repository is " + "published"

# Transient truths must never be pinned in release docs: the moment the
# reviewed clean-history root is pushed, any claim that the repository is
# empty, has no commits, or has zero refs becomes false. Composed from
# fragments so no tracked file ever contains the claims literally.
TRANSIENT_EMPTY_NEEDLES = (
    "empty " + "repository",
    "repository " + "is empty",
    "contains no " + "commits",
    "zero " + "refs",
)

RELEASE_DOCS = ("README.md", "PUBLIC_RELEASE_CHECKLIST.md", "SECURITY.md")


def flat(text):
    """Lowercase with all whitespace (including wraps) collapsed."""
    return " ".join(text.lower().split())


def checklist_items():
    """PUBLIC_RELEASE_CHECKLIST.md entries ('- [x] …'/'- [ ] …') with their
    indented continuation lines flattened onto one string each."""
    text = (REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
    items, current = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("- ["):
            current = [stripped]
            items.append(current)
        elif current is not None and line[:1] in (" ", "\t") and stripped:
            current.append(stripped)
        else:
            current = None
    return [" ".join(item) for item in items]


def pyproject():
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


class TestLicenseFile(unittest.TestCase):
    def read(self):
        path = REPO / "LICENSE"
        self.assertTrue(path.is_file(), "LICENSE is missing")
        return path.read_text(encoding="utf-8")

    def test_license_is_the_standard_mit_text(self):
        text = self.read()
        self.assertTrue(text.lstrip().startswith("MIT License"))
        for phrase in (
            "Permission is hereby granted, free of charge",
            "The above copyright notice and this permission notice",
            'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND',
        ):
            self.assertIn(phrase, text, f"MIT text must contain: {phrase!r}")

    def test_copyright_line_is_exact_with_no_invented_identity(self):
        text = self.read()
        self.assertIn(COPYRIGHT_LINE, text)
        self.assertNotIn("@", text,
                         "LICENSE must not contain an email/contact address")
        self.assertIsNone(
            re.search(r"(?i)\b(inc|llc|ltd|corp|gmbh)\b", text),
            "LICENSE must not invent a corporation",
        )

    def test_no_alternate_license_files(self):
        for name in ("LICENSE.md", "LICENSE.txt", "COPYING"):
            self.assertFalse((REPO / name).exists(),
                             f"{name} must not exist beside LICENSE")


class TestPyprojectMitMetadata(unittest.TestCase):
    def test_license_metadata_is_mit(self):
        # setuptools 68 (the pinned offline build) supports the table form.
        self.assertEqual(pyproject()["project"]["license"], {"text": "MIT"})

    def test_no_stale_placeholder_wording(self):
        raw = (REPO / "pyproject.toml").read_text(encoding="utf-8").lower()
        self.assertNotIn(STALE_PLACEHOLDER.lower(), raw)
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), raw)

    def test_official_project_urls_are_exact(self):
        self.assertEqual(pyproject()["project"].get("urls"), EXPECTED_URLS)

    def test_version_and_console_scripts_unchanged(self):
        data = pyproject()["project"]
        self.assertEqual(data["version"], "0.2.0")
        self.assertEqual(data["scripts"], EXPECTED_SCRIPTS)
        self.assertNotIn("fs", data["scripts"])


class TestDocsIdentifyMitTruthfully(unittest.TestCase):
    def test_readme_states_mit_and_official_url_without_stale_wording(self):
        text = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("MIT", text)
        self.assertIn(OFFICIAL_URL, text)
        lowered = text.lower()
        self.assertNotIn(STALE_PLACEHOLDER.lower(), lowered)
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), lowered)

    def test_checklist_license_blocker_is_resolved_but_release_stays_blocked(self):
        text = (REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- [ ]") and "license" in stripped.lower():
                self.fail(f"unchecked license blocker reintroduced: {line!r}")
        lowered = text.lower()
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), lowered)
        self.assertIn("mit", lowered)
        self.assertIn(OFFICIAL_URL, text)
        # Release itself stays blocked: history is dirty until a reviewed
        # clean-history export exists, and no remote may be created before.
        self.assertIn("blocked", lowered)
        self.assertIn("never be pushed", lowered)

    def test_security_md_names_the_official_repo_and_private_reporting(self):
        text = (REPO / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("private vulnerability reporting", text.lower())
        self.assertIn(OFFICIAL_URL, text)
        self.assertIsNone(
            re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text),
            "SECURITY.md must not invent an email/contact address",
        )

    def test_docs_do_not_claim_the_repo_is_public_or_published(self):
        # The repository exists but is PRIVATE; nothing has been pushed.
        # Docs must not claim any form of public availability.
        for name in RELEASE_DOCS:
            lowered = flat((REPO / name).read_text(encoding="utf-8"))
            for claim in ("is now public", "already public", "now live",
                          "has been published"):
                self.assertNotIn(claim, lowered,
                                 f"{name} must not claim the repo is live")

    def test_docs_do_not_claim_the_repo_is_uncreated(self):
        # The official repository was created (private); stale wording
        # claiming otherwise must be gone from every release doc.
        for name in RELEASE_DOCS:
            lowered = flat((REPO / name).read_text(encoding="utf-8"))
            for needle in STALE_UNCREATED_NEEDLES:
                self.assertNotIn(
                    needle, lowered,
                    f"{name} still claims the official repository is "
                    "uncreated",
                )

    def test_docs_never_pin_the_transient_empty_repo_state(self):
        # True-today claims that the official repository is empty or
        # commitless would become false the moment the reviewed
        # clean-history root is pushed; release docs must carry only
        # durable wording.
        for name in RELEASE_DOCS:
            lowered = flat((REPO / name).read_text(encoding="utf-8"))
            for needle in TRANSIENT_EMPTY_NEEDLES:
                self.assertNotIn(
                    needle, lowered,
                    f"{name} pins the transient repository state "
                    f"({needle!r}); use durable wording instead",
                )

    def test_security_reporting_is_github_native_and_not_claimed_enabled(self):
        text = (REPO / "SECURITY.md").read_text(encoding="utf-8")
        lowered = flat(text)
        # The repository exists, so reporting must not be conditioned on a
        # future publication — but private vulnerability reporting was NOT
        # verified enabled, so SECURITY must not claim that it is, and must
        # say what to do if the GitHub-native button is absent.
        self.assertNotIn(STALE_FUTURE_PUBLICATION, lowered)
        self.assertNotIn("reporting is enabled", lowered)
        self.assertIn("report a vulnerability", lowered)
        self.assertIn("security", lowered)
        self.assertIn("public issue", lowered)

    def test_checklist_records_the_private_repo_existence_durably(self):
        # Durable wording only: the checked item says the official private
        # repository exists and is reserved for the independently reviewed
        # clean-history root — never that it is empty or commitless.
        checked = [flat(item) for item in checklist_items()
                   if item.startswith("- [x]")]
        self.assertTrue(
            any("official private repository" in item and "exists" in item
                and "reserved" in item and "clean-history root" in item
                for item in checked),
            "checklist must record, in durable wording, that the official "
            "private repository exists and is reserved for the reviewed "
            f"clean-history root; checked items: {checked}",
        )

    def test_checklist_keeps_export_review_and_visibility_unchecked(self):
        unchecked = [flat(item) for item in checklist_items()
                     if item.startswith("- [ ]")]
        for word in ("export", "review", "visibility"):
            self.assertTrue(
                any(word in item for item in unchecked),
                f"an unchecked blocker must still cover {word!r}; "
                f"unchecked items: {unchecked}",
            )


class TestReadinessCheckerGuardsMitState(unittest.TestCase):
    """The strengthened checker must FAIL a tree where the MIT decision
    regresses. Runs against a disposable git tree built from the current
    working-tree files so nothing here touches the real repo.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="fs-mit-guard-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.repo = Path(cls.tmp.name) / "tree"
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=REPO, capture_output=True,
            text=True, check=True,
        ).stdout
        cls.tracked = [name for name in out.split("\0") if name]
        for name in cls.tracked + ["LICENSE"]:
            src = REPO / name
            if not src.is_file():
                continue  # RED phase: LICENSE does not exist yet
            dst = cls.repo / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        subprocess.run(["git", "init", "-q", str(cls.repo)], check=True)
        subprocess.run(["git", "-C", str(cls.repo), "add", "-A"], check=True)
        spec = importlib.util.spec_from_file_location(
            "public_readiness_check_mit_guard",
            REPO / "tests" / "public_readiness_check.py",
        )
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    def scan(self):
        findings = []
        original = self.checker.REPO
        self.checker.REPO = self.repo
        try:
            self.checker.check_tree_text(findings)
            self.checker.check_naming(findings)
            self.checker.check_license(findings)
            self.checker.check_docs(findings)
            self.checker.check_notices(findings)
        finally:
            self.checker.REPO = original
        return findings

    def mutate(self, name, transform):
        path = self.repo / name
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        path.write_bytes(transform(original))

    def assert_finding(self, findings, fragment):
        self.assertTrue(
            [f for f in findings if fragment.lower() in f.lower()],
            f"expected a finding mentioning {fragment!r}; got: {findings}",
        )

    def test_clean_copy_has_no_findings(self):
        self.assertEqual(self.scan(), [])

    def test_missing_license_file_fails(self):
        path = self.repo / "LICENSE"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        path.unlink()
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "LICENSE")

    def test_non_mit_license_text_fails(self):
        self.mutate("LICENSE",
                    lambda _: b"All rights reserved.\n")
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "LICENSE")

    def test_wrong_copyright_holder_fails(self):
        self.mutate("LICENSE", lambda raw: raw.replace(
            COPYRIGHT_LINE.encode(), b"Copyright (c) 2026 Somebody Else"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "copyright")

    def test_pyproject_reverted_to_placeholder_fails(self):
        stale = STALE_PLACEHOLDER.encode()
        self.mutate("pyproject.toml",
                    lambda raw: raw.replace(b'{ text = "MIT" }',
                                            b'{ text = "' + stale + b'" }'))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "license")

    def test_project_url_drift_fails(self):
        self.mutate("pyproject.toml",
                    lambda raw: raw.replace(b"getaskclaw", b"someoneelse"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "url")

    def test_missing_project_urls_fails(self):
        self.mutate("pyproject.toml", lambda raw: raw.replace(
            b"[project.urls]", b"[project.no-urls]"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "url")

    def test_readme_reintroducing_the_stale_blocker_fails(self):
        for stale in (STALE_PLACEHOLDER, STALE_BLOCKER_WORD):
            with self.subTest(stale=stale):
                self.mutate("README.md", lambda raw, s=stale: raw +
                            f"\nThe license is {s}.\n".encode())
                findings = self.scan()
                self.doCleanups()
                self.assert_finding(findings, "README.md")

    def test_checklist_reintroducing_the_license_blocker_fails(self):
        line = f"\n- [ ] **License is {STALE_BLOCKER_WORD}.**\n"
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md",
                    lambda raw: raw + line.encode())
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "PUBLIC_RELEASE_CHECKLIST.md")

    def test_checklist_must_keep_the_history_warning(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"never be pushed", b"eventually be pushed"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "history")

    def test_docs_reintroducing_the_uncreated_claim_fails(self):
        stale_line = ("\nNote: the repository has " +
                      "not been created yet.\n").encode()
        for name in RELEASE_DOCS:
            with self.subTest(doc=name):
                self.mutate(name, lambda raw, s=stale_line: raw + s)
                findings = self.scan()
                self.doCleanups()
                self.assert_finding(findings, name)

    def test_docs_reintroducing_a_transient_empty_claim_fails(self):
        # Each stale line is composed so this file never contains the
        # banned claim literally; each must flatten onto a banned needle.
        stale_lines = (
            "\nNote: it is still an empty " + "repository.\n",
            "\nNote: the official repository " + "is empty for now.\n",
            "\nNote: the repository contains no " + "commits yet.\n",
            "\nNote: the repository still has zero " + "refs.\n",
        )
        for name in RELEASE_DOCS:
            for stale in stale_lines:
                with self.subTest(doc=name, stale=stale.strip()):
                    self.mutate(name, lambda raw, s=stale.encode(): raw + s)
                    findings = self.scan()
                    self.doCleanups()
                    self.assert_finding(findings, name)

    def test_security_conditioning_on_a_future_publication_fails(self):
        stale = ("\nUse it once the repository is " +
                 "published.\n").encode()
        self.mutate("SECURITY.md", lambda raw: raw + stale)
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "SECURITY.md")

    def test_checklist_losing_the_blocked_status_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md",
                    lambda raw: raw.replace(b"BLOCKED", b"READY"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "blocked")

    def test_checklist_checking_off_the_visibility_blocker_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"- [ ] **Repository visibility",
            b"- [x] **Repository visibility"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "visibility")

    def test_checklist_checking_off_the_export_review_blocker_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"- [ ] **Final clean-history export",
            b"- [x] **Final clean-history export"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "export")

    def test_security_md_losing_the_official_url_fails(self):
        self.mutate("SECURITY.md",
                    lambda raw: raw.replace(b"getaskclaw", b"example"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "SECURITY.md")

    def test_checker_pass_output_keeps_the_dirty_history_warning(self):
        # End-to-end on the clean disposable tree: exit 0 AND the PASS line
        # still says history is not covered and must not be pushed publicly.
        proc = subprocess.run(
            [sys.executable, str(self.repo / "tests" / "public_readiness_check.py")],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0,
                         f"checker failed on clean tree:\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("must not be pushed publicly", proc.stdout)


if __name__ == "__main__":
    unittest.main()
