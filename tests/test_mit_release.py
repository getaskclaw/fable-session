"""MIT release contract for the CURRENT tracked tree.

Pins the resolved license decision and the official public location:

- `LICENSE` is the standard MIT license with the exact copyright line
  `Copyright (c) 2026 AskClaw contributors` — no invented corporation,
  personal legal name, email, or contact address;
- `pyproject.toml` metadata says MIT (setuptools-68-compatible
  `license = { text = "MIT" }`) and carries the exact official project
  URLs at https://github.com/getaskclaw/fable-session;
- README (the Simplified-Chinese landing page),
  PUBLIC_RELEASE_CHECKLIST.md, and SECURITY.md truthfully identify
  MIT, the official repository URL, and GitHub private vulnerability
  reporting — the official repository is PUBLIC, holds exactly the
  independently reviewed clean history, and has private vulnerability
  reporting enabled and verified (recorded in the checklist), so the docs
  must neither claim it is still uncreated or private, nor pin a
  transient momentary state (empty / commitless / zero-ref claims). The
  `v0.3.0-beta.1` tag workflow succeeded: README and checklist must
  record the live GitHub prerelease at its exact releases/tag URL, with
  no stale pending-tag wording and package-index publication still out
  of scope;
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

# 0.3.0b1: the three one-migration-release aliases are removed.
EXPECTED_SCRIPTS = {
    "fable-session": "fable_session.cli:main",
}

# Composed: the resolved-blocker words must never appear literally in any
# tracked file, including this one.
STALE_PLACEHOLDER = "Propri" + "etary"
STALE_BLOCKER_WORD = "undec" + "ided"

# The official repository now exists (public). Stale wording claiming it
# is uncreated — and SECURITY conditioning its reporting channel on a
# future publication — is composed from fragments so no tracked file ever
# contains it literally. Docs wrap lines, so needle scans run on
# whitespace-normalized text (see flat()).
STALE_UNCREATED_NEEDLES = (
    "not been " + "created",
    "not yet " + "created",
    "not " + "created yet",
)
STALE_FUTURE_PUBLICATION = "once the repository is " + "published"

# The repository is PUBLIC since the visibility flip; release docs
# regressing to the pre-flip private state are stale. Composed so no
# tracked file contains the claims literally; matched
# whitespace-normalized.
STALE_PRIVATE_NEEDLES = (
    "official private " + "repository",
    "repository is " + "private",
    "while the repository is " + "private",
    "still " + "private",
)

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

# The live prerelease: tag pushed, release workflow succeeded, GitHub
# prerelease created at exactly this URL.
RELEASE_URL = OFFICIAL_URL + "/releases/tag/v0.3.0-beta.1"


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
    def test_license_metadata_is_spdx_mit_with_license_files(self):
        # 0.3.0b1 public packaging: current SPDX expression form (PEP 639)
        # plus explicit license files; the build requirement is a
        # PEP-639-capable setuptools.
        project = pyproject()["project"]
        self.assertEqual(project["license"], "MIT")
        self.assertEqual(project["license-files"], ["LICENSE"])

    def test_build_backend_supports_pep_639(self):
        requires = pyproject()["build-system"]["requires"]
        self.assertTrue(
            any(req.startswith("setuptools>=") and
                int(req.split(">=")[1].split(".")[0].split(",")[0]) >= 77
                for req in requires),
            f"PEP 639 metadata needs setuptools>=77; got {requires}",
        )

    def test_no_stale_placeholder_wording(self):
        raw = (REPO / "pyproject.toml").read_text(encoding="utf-8").lower()
        self.assertNotIn(STALE_PLACEHOLDER.lower(), raw)
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), raw)

    def test_official_project_urls_are_exact(self):
        self.assertEqual(pyproject()["project"].get("urls"), EXPECTED_URLS)

    def test_version_and_console_scripts_pinned(self):
        data = pyproject()["project"]
        self.assertEqual(data["version"], "0.3.0b1")
        self.assertEqual(data["scripts"], EXPECTED_SCRIPTS)
        self.assertNotIn("fs", data["scripts"])


class TestPublicPackagingMetadata(unittest.TestCase):
    """0.3.0b1 public-beta packaging: README as long description, honest
    classifiers, and zero runtime dependencies."""

    def test_readme_is_the_long_description(self):
        self.assertEqual(pyproject()["project"]["readme"], "README.md")

    def test_requires_python_and_no_runtime_dependencies(self):
        project = pyproject()
        self.assertEqual(project["project"]["requires-python"], ">=3.12")
        self.assertEqual(project["project"].get("dependencies", []), [],
                         "runtime dependencies must stay empty (stdlib only)")

    def test_classifiers_are_useful_and_honest(self):
        classifiers = pyproject()["project"]["classifiers"]
        for expected in (
            "Development Status :: 4 - Beta",
            "Environment :: Console",
            "Intended Audience :: Developers",
            "Operating System :: POSIX :: Linux",
            "Programming Language :: Python :: 3.12",
            "Topic :: Software Development",
        ):
            self.assertIn(expected, classifiers)
        # PEP 639: no License :: classifiers beside an SPDX expression, and
        # no cross-platform claims beyond the tested combination.
        self.assertFalse([c for c in classifiers if c.startswith("License ::")])
        for banned in ("Operating System :: OS Independent",
                       "Operating System :: Microsoft :: Windows",
                       "Operating System :: MacOS"):
            self.assertNotIn(banned, classifiers)


class TestDocsIdentifyMitTruthfully(unittest.TestCase):
    def test_readme_states_mit_and_official_url_without_stale_wording(self):
        text = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("MIT", text)
        self.assertIn(OFFICIAL_URL, text)
        lowered = text.lower()
        self.assertNotIn(STALE_PLACEHOLDER.lower(), lowered)
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), lowered)

    def test_checklist_license_blocker_is_resolved_and_status_is_public(self):
        text = (REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- [ ]") and "license" in stripped.lower():
                self.fail(f"unchecked license blocker reintroduced: {line!r}")
        lowered = text.lower()
        self.assertNotIn(STALE_BLOCKER_WORD.lower(), lowered)
        self.assertIn("mit", lowered)
        self.assertIn(OFFICIAL_URL, text)
        # Post-flip: the source is public, the stale BLOCKED status must
        # be gone, and the permanent dirty-history warning must stay.
        self.assertNotIn("blocked", lowered)
        self.assertIn("the source is public", flat(text))
        self.assertIn("never be pushed", lowered)

    def test_security_md_names_the_official_repo_and_private_reporting(self):
        text = (REPO / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("private vulnerability reporting", text.lower())
        self.assertIn(OFFICIAL_URL, text)
        self.assertIsNone(
            re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text),
            "SECURITY.md must not invent an email/contact address",
        )

    def test_docs_say_public_and_record_the_live_prerelease(self):
        # The repository IS public and the v0.3.0-beta.1 tag workflow
        # succeeded: README (in Chinese) and the checklist must say so
        # and point at the exact releases/tag URL.
        readme_text = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("仓库已公开", flat(readme_text))
        self.assertIn(RELEASE_URL, readme_text)
        checklist_text = (
            REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
        self.assertIn("the source is public", flat(checklist_text))
        self.assertIn(RELEASE_URL, checklist_text)
        # No stale pending-tag wording may survive the release. Composed
        # so this file never contains the claims literally.
        stale_pending = (
            "does not exist " + "yet",
            "prerelease tag " + "is pending",
            "sole remaining operational " + "action",
            "until that workflow " + "succeeds",
        )
        for name in RELEASE_DOCS:
            lowered = flat((REPO / name).read_text(encoding="utf-8"))
            for claim in stale_pending:
                self.assertNotIn(
                    claim, lowered,
                    f"{name} still carries stale pending-tag wording")
        # PyPI stays out of scope: the docs may only mention it to say
        # the package is NOT there.
        self.assertIn("没有发布到 PyPI", readme_text)
        self.assertIn("out of scope", flat(checklist_text))

    def test_docs_do_not_claim_the_repo_is_private(self):
        # Post-flip: any claim that the official repository is (still)
        # private is stale.
        for name in RELEASE_DOCS:
            lowered = flat((REPO / name).read_text(encoding="utf-8"))
            for needle in STALE_PRIVATE_NEEDLES:
                self.assertNotIn(
                    needle, lowered,
                    f"{name} still claims the official repository is "
                    "private",
                )

    def test_docs_do_not_claim_the_repo_is_uncreated(self):
        # The official repository was created (now public); stale wording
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
        # Reporting is enabled and verified — that operational fact is
        # recorded in PUBLIC_RELEASE_CHECKLIST.md. SECURITY.md itself
        # stays purely descriptive (the Security-tab button plus what to
        # do if it is ever absent), so its wording can never go stale, and
        # it still must not be conditioned on a future publication.
        self.assertNotIn(STALE_FUTURE_PUBLICATION, lowered)
        self.assertNotIn("reporting is enabled", lowered)
        self.assertIn("report a vulnerability", lowered)
        self.assertIn("security", lowered)
        self.assertIn("public issue", lowered)

    def test_checklist_records_the_reviewed_clean_root_durably(self):
        # Post-flip truth: the official (now public) repository holds
        # exactly one reviewed clean root commit with only reviewed work
        # on top — the clean-history export blocker is resolved. Durable
        # wording only (never "empty"/"commitless").
        checked = [flat(item) for item in checklist_items()
                   if item.startswith("- [x]")]
        self.assertTrue(
            any("official repository" in item
                and "reviewed clean root commit" in item
                for item in checked),
            "checklist must record, in durable wording, that the official "
            "repository holds the one reviewed clean root commit; "
            f"checked items: {checked}",
        )
        self.assertTrue(
            any("export" in item for item in checked),
            "the clean-history export blocker is resolved and must be "
            f"recorded as such; checked items: {checked}",
        )

    def test_checklist_resolves_visibility_reporting_and_protection(self):
        items = checklist_items()
        unchecked = [flat(item) for item in items
                     if item.startswith("- [ ]")]
        checked = [flat(item) for item in items
                   if item.startswith("- [x]")]
        for phrase in ("visibility", "vulnerability reporting",
                       "branch protection"):
            self.assertTrue(
                any(phrase in item for item in checked),
                f"a checked item must record the resolved {phrase!r} "
                f"gate; checked items: {checked}",
            )
            self.assertFalse(
                [item for item in unchecked if phrase in item],
                f"{phrase!r} is resolved post-flip and must not regress "
                f"to an unchecked blocker; unchecked items: {unchecked}",
            )
        # The export/review blocker stays resolved too.
        self.assertFalse(
            [item for item in unchecked if "export" in item],
            f"the export blocker is resolved; unchecked items: {unchecked}",
        )

    def test_checklist_records_the_shipped_prerelease_with_nothing_open(self):
        items = checklist_items()
        unchecked = [flat(item) for item in items
                     if item.startswith("- [ ]")]
        self.assertEqual(
            unchecked, [],
            "the v0.3.0-beta.1 prerelease shipped — no unchecked "
            f"operational action may remain; unchecked items: {unchecked}",
        )
        checked = [flat(item) for item in items
                   if item.startswith("- [x]")]
        self.assertTrue(
            any("v0.3.0-beta.1" in item and "prerelease tag" in item
                and "releases/tag/v0.3.0-beta.1" in item
                for item in checked),
            "a checked item must record the shipped v0.3.0-beta.1 "
            "prerelease tag with its GitHub release URL; "
            f"checked items: {checked}",
        )

    def test_checklist_records_reporting_enabled_after_the_flip(self):
        # Private vulnerability reporting is a PUBLIC-repository setting:
        # the checklist must record that it was enabled immediately AFTER
        # the visibility flip and verified — never that it was switched on
        # while the repository was private.
        text = flat((REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text("utf-8"))
        self.assertNotIn("while private, enable private vulnerability", text)
        self.assertIn("immediately after", text)
        self.assertIn("public-repository setting", text)
        self.assertIn("verified", text)

    def test_checklist_keeps_a_full_history_scan_gate(self):
        text = (REPO / "PUBLIC_RELEASE_CHECKLIST.md").read_text("utf-8")
        self.assertIn("full_history_readiness_check", text,
                      "the release gate must name the exact full-history "
                      "scan for the exact release commit")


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
                    lambda raw: raw.replace(b'license = "MIT"',
                                            b'license = "' + stale + b'"'))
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

    def test_checklist_regressing_to_a_blocked_status_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw +
                    b"\n**Status: public release is " + b"BLOCKED.**\n")
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "blocked")

    def test_readme_regressing_to_a_blocked_release_claim_fails(self):
        self.mutate("README.md", lambda raw: raw +
                    b"\nPublic release remains " + b"blocked.\n")
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "README.md")

    def test_checklist_unchecking_the_visibility_record_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"- [x] **Repository visibility",
            b"- [ ] **Repository visibility"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "visibility")

    def test_checklist_losing_the_full_history_gate_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"full_history_readiness_check", b"some_other_check"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "full-history")

    def test_checklist_unchecking_the_reporting_record_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"- [x] **Private vulnerability reporting",
            b"- [ ] **Private vulnerability reporting"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "vulnerability reporting")

    def test_checklist_unchecking_the_prerelease_record_fails(self):
        # The prerelease shipped; regressing its record to an unchecked
        # blocker would be untruthful.
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"- [x] **Prerelease tag and GitHub prerelease",
            b"- [ ] **Prerelease tag and GitHub prerelease"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "v0.3.0-beta.1")

    def test_checklist_dropping_the_prerelease_record_fails(self):
        self.mutate("PUBLIC_RELEASE_CHECKLIST.md", lambda raw: raw.replace(
            b"Prerelease tag", b"Tag").replace(
            b"prerelease tag", b"tag"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "prerelease tag")

    def test_readme_losing_the_release_url_fails(self):
        self.mutate("README.md", lambda raw: raw.replace(
            b"/releases/tag/v0.3.0-beta.1", b"/releases"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "README.md: must link")

    def test_docs_claiming_the_repo_is_private_fails(self):
        stale = ("\nNote: the official repository " +
                 "is private.\n").encode()
        for name in RELEASE_DOCS:
            with self.subTest(doc=name):
                self.mutate(name, lambda raw, s=stale: raw + s)
                findings = self.scan()
                self.doCleanups()
                self.assert_finding(findings, name)

    def test_security_md_losing_the_official_url_fails(self):
        self.mutate("SECURITY.md",
                    lambda raw: raw.replace(b"getaskclaw", b"example"))
        findings = self.scan()
        self.doCleanups()
        self.assert_finding(findings, "SECURITY.md")

    def test_checker_pass_output_points_at_the_full_history_gate(self):
        # End-to-end on the clean disposable tree: exit 0 AND the PASS line
        # states its tree-only scope, names the separate full-history gate,
        # and keeps the warning that the ORIGINAL pre-export working
        # history must not be pushed publicly.
        proc = subprocess.run(
            [sys.executable, str(self.repo / "tests" / "public_readiness_check.py")],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0,
                         f"checker failed on clean tree:\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("current tracked tree only", proc.stdout)
        self.assertIn("full_history_readiness_check", proc.stdout)
        self.assertIn("must not be pushed publicly", proc.stdout)


if __name__ == "__main__":
    unittest.main()
