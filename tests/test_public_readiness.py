"""Public-readiness contract for the CURRENT tracked tree.

Two layers, both deterministic and offline:

- an inline scan of every git-tracked file for internal identifiers. The
  needles are composed from fragments so this test can hunt them without
  ever containing them; there are NO exemptions for these;
- the standalone checker (`tests/public_readiness_check.py`, also run by
  CI) must exist and exit 0 on the tracked tree.

Plus the guardrail files of the migration release: the rewritten README
notices, SECURITY.md without an invented contact, the public-release
checklist that truthfully records the post-flip public-beta status (the
source is public; only the v0.3.0-beta.1 prerelease tag is pending), and
a parseable CI workflow.

History is out of scope here by design: the readiness check covers the
current tree only. Old history still contains the removed internal
references and must never be pushed publicly (PUBLIC_RELEASE_CHECKLIST.md).
"""

import hashlib
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Beginner-first documentation layout: README is the landing page, the
# deep operator/agent material lives in docs/, and the user-supplied
# "Session paused" screenshot is preserved byte-for-byte.
QUICKSTART = REPO / "docs" / "QUICKSTART.md"
REFERENCE = REPO / "docs" / "REFERENCE.md"
SCREENSHOT_RELPATH = "docs/assets/fable-5-session-paused.jpg"
SCREENSHOT = REPO / SCREENSHOT_RELPATH
SCREENSHOT_SHA256 = (
    "7df5717543f0b5b6853b0e302708d2f68c1b251a7f72719e4e2a927b2e86a54f"
)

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
        # The landing page is Simplified Chinese; the notice is too.
        text = self.read()
        self.assertIn("非官方", text)
        self.assertIn("与 Anthropic 无关", text)

    def test_does_not_bypass_safeguards_is_obvious(self):
        self.assertIn("不绕过任何安全机制", self.read().replace("**", ""))

    def test_examples_use_only_the_canonical_cli(self):
        # New docs use `fable-session run|audit|watch`; the legacy names may
        # appear only in the migration/deprecation section.
        text = self.read()
        self.assertIn("fable-session run", text)
        self.assertIn("fable-session audit", text)
        self.assertIn("fable-session watch", text)


class TestPublicBetaDocs(unittest.TestCase):
    """0.3.0b1 README/SECURITY contract: real installation guidance, honest
    prerequisites and platform claims, and the prerelease tag name. The
    deep payload/budget/usage/migration contracts moved with their prose to
    docs/REFERENCE.md and are enforced there (TestReferenceDoc)."""

    def read(self, name="README.md"):
        return (REPO / name).read_text(encoding="utf-8")

    def test_readme_has_an_installation_section(self):
        text = self.read()
        self.assertIn("## 安装", text)
        # Pre-index beta: every install form is tag-pinned to the reviewed
        # prerelease tag — never a bare index name.
        pinned = "git+https://github.com/getaskclaw/fable-session@v0.3.0-beta.1"
        self.assertIn(f'pipx install "{pinned}"', text)
        self.assertIn(f'uv tool install "fable-session @ {pinned}"', text)
        self.assertIn(f'pip install "fable-session @ {pinned}"', text)

    def test_no_doc_recommends_unqualified_index_installs(self):
        # Until the name is actually owned/published on the package index,
        # an unqualified install could fetch nothing — or a squatter. The
        # ban covers every user-facing doc, not just the README.
        for path in (REPO / "README.md", QUICKSTART, REFERENCE):
            text = path.read_text(encoding="utf-8")
            for banned in ("pipx install fable-session",
                           "uv tool install fable-session",
                           "pip install fable-session"):
                self.assertNotIn(
                    banned, text,
                    f"{path.name}: unqualified command recommended: "
                    f"{banned!r}")

    def test_readme_pre_index_warning_precedes_every_install_command(self):
        text = self.read()
        warning = text.find("没有发布到 PyPI")
        self.assertNotEqual(warning, -1, "the pre-index warning is missing")
        installs = [idx for idx in (text.find("pipx install"),
                                    text.find("uv tool install"),
                                    text.find("pip install"))
                    if idx != -1]
        self.assertTrue(installs)
        self.assertLess(warning, min(installs),
                        "the pre-index warning must come before every "
                        "install command")

    def test_readme_links_the_live_prerelease(self):
        # The v0.3.0-beta.1 tag and GitHub prerelease exist: the README
        # must point at the exact releases/tag URL so the tag-pinned
        # install commands are verifiably live.
        text = self.read()
        release_url = ("https://github.com/getaskclaw/fable-session"
                       "/releases/tag/v0.3.0-beta.1")
        self.assertIn(release_url, text)
        self.assertLess(text.find(release_url), text.find("pipx install"),
                        "the live-prerelease pointer belongs with the "
                        "install warning, before the commands")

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

    def test_readme_names_the_prerelease_tag(self):
        text = self.read()
        self.assertIn("0.3.0b1", text)
        self.assertIn("v0.3.0-beta.1", text)

    def test_security_supports_the_0_3_line(self):
        text = self.read("SECURITY.md")
        self.assertIn("0.3.x", text)
        self.assertNotIn("(0.2.x)", text)


def _norm(text):
    """Lowercase, bold markers stripped, whitespace (incl. wraps)
    collapsed — for prose needles that may wrap across lines."""
    return " ".join(text.replace("**", "").lower().split())


class TestBeginnerReadme(unittest.TestCase):
    """The README is a beginner-first landing page: one-sentence
    explanation, the preserved 'Session paused' screenshot with its
    visible message as indexable plain text, explicit
    what-it-does/does-not-do framing, and links into docs/."""

    def read(self):
        return (REPO / "README.md").read_text(encoding="utf-8")

    def test_readme_stays_a_short_landing_page(self):
        # Roughly 150-250 lines; a loose band, never an exact count.
        lines = len(self.read().splitlines())
        self.assertGreaterEqual(lines, 100, "landing page suspiciously bare")
        self.assertLessEqual(
            lines, 300,
            "README grew past a beginner landing page — move deep "
            "material to docs/REFERENCE.md")

    def test_readme_opens_with_a_one_sentence_beginner_explanation(self):
        text = _norm(self.read())
        for needle in ("本地 python 封装",
                       "claude code",
                       "不是模型",
                       "不是 anthropic 的产品"):
            self.assertIn(needle, text,
                          f"beginner explanation missing: {needle!r}")

    def test_readme_shows_the_screenshot_near_the_top(self):
        text = self.read()
        self.assertIn("你见过这个画面吗", text)
        self.assertIn(SCREENSHOT_RELPATH, text)
        # "Near the top": before the install section, not buried below it.
        self.assertLess(text.find(SCREENSHOT_RELPATH),
                        text.find("## 安装"),
                        "screenshot must appear before the install section")

    def test_readme_transcribes_the_screenshot_as_indexable_text(self):
        text = self.read()
        # Exact numbered options, preserved verbatim.
        self.assertIn("1. Switch to Opus 4.8", text)
        self.assertIn("2. Edit prompt and retry with Fable 5", text)
        # The visible message, wrap-tolerant.
        flat = _norm(text)
        for needle in (
            "session paused",
            "fable 5's safeguards flagged this message",
            "the safeguards are intentionally broad right now and may "
            "flag safe and routine coding, cybersecurity, or biology "
            "work",
            "these measures let us bring you mythos-level capabilities "
            "sooner, and we're working to refine them",
            "send feedback with /feedback or learn more",
        ):
            self.assertIn(needle, flat,
                          f"indexable transcription missing: {needle!r}")

    def test_readme_spells_out_what_it_never_does_to_a_paused_run(self):
        flat = _norm(self.read())
        for needle in ("不会继续已暂停的运行",
                       "不会修改或重试被标记的 prompt",
                       "不会切换模型",
                       "真实的暂停会被记录"):
            self.assertIn(needle, flat,
                          f"no-bypass wording missing: {needle!r}")

    def test_readme_explains_the_pause_in_chinese_right_after_the_shot(self):
        # The English transcription stays verbatim for search; the very
        # next prose must say, in Chinese, what fable-session never does
        # after a real pause.
        text = self.read()
        transcription_end = text.find("2. Edit prompt and retry with Fable 5")
        self.assertNotEqual(transcription_end, -1)
        explanation = text.find("不会继续已暂停的运行")
        self.assertNotEqual(explanation, -1)
        self.assertLess(transcription_end, explanation)
        self.assertLess(explanation - transcription_end, 400,
                        "the Chinese no-bypass explanation must follow "
                        "the transcription immediately")

    def test_readme_keeps_a_plain_privacy_warning(self):
        self.assertIn("不要把密钥写进任务文件", _norm(self.read()))

    def test_readme_links_quickstart_and_reference(self):
        text = self.read()
        self.assertIn("docs/QUICKSTART.md", text)
        self.assertIn("docs/REFERENCE.md", text)

    def test_readme_keeps_natural_discovery_phrases(self):
        # What a stuck user would actually search for — English terms
        # stay English, the concepts are findable in Chinese.
        text = self.read()
        for phrase in ("Claude Code", "Fable 5", "Session paused",
                       "有边界的上下文", "不自动 fallback",
                       "tmux", "JSONL", "audit", "manifest"):
            self.assertIn(phrase, text,
                          f"discovery phrase missing: {phrase!r}")

    def test_screenshot_bytes_are_preserved_exactly(self):
        self.assertTrue(SCREENSHOT.is_file(), f"{SCREENSHOT_RELPATH} missing")
        digest = hashlib.sha256(SCREENSHOT.read_bytes()).hexdigest()
        self.assertEqual(
            digest, SCREENSHOT_SHA256,
            "the user-supplied screenshot was altered — its bytes must be "
            "preserved exactly (no crop, recompress, or redraw)")

    def test_screenshot_is_tracked(self):
        out = subprocess.run(
            ["git", "ls-files", "--error-unmatch", SCREENSHOT_RELPATH],
            cwd=REPO, capture_output=True, text=True,
        )
        self.assertEqual(out.returncode, 0,
                         f"{SCREENSHOT_RELPATH} must be git-tracked")


VALIDATION = REPO / "docs" / "VALIDATION.md"

# The verified evidence of the one real smoke (Linux, Claude Code
# 2.1.208): exact marker, exact measured cost, and the budget value that
# was only a smoke-test fixture. Fixed facts, quoted verbatim.
SMOKE_MARKER = "FABLE_BETA1_SMOKE_OK"
SMOKE_COST = "$0.15400099999999997"
SMOKE_BUDGET_FLAG = "--max-budget-usd 0.5"


class TestEvidenceFirstReadme(unittest.TestCase):
    """The README answers why try / why trust / who it is for / what is
    still limited — with verified evidence only, a link to the validation
    record, and no marketing superlatives. Phrase needles only: no
    snapshots, no exact line or test counts."""

    def read(self):
        return (REPO / "README.md").read_text(encoding="utf-8")

    def test_readme_has_the_four_evidence_sections(self):
        text = self.read()
        for heading in ("## 为什么值得一试", "## 凭什么信它",
                        "## 适合谁", "## 目前的限制"):
            self.assertIn(heading, text, f"heading missing: {heading!r}")

    def test_why_try_names_the_practical_gains_without_promises(self):
        flat = _norm(self.read())
        for needle in ("每次拼出同样的简报", "锁定", "不自动 fallback",
                       "自己的 manifest", "模型", "audit"):
            self.assertIn(needle, flat, f"why-try gain missing: {needle!r}")
        # Never a promise of pause avoidance.
        self.assertIn("不保证", flat)

    def test_why_trust_uses_only_the_verified_evidence(self):
        text = self.read()
        flat = _norm(text)
        for needle in ("500+", "受保护", "标准库",
                       "每一个可达的", "离线", "commit sha",
                       "claude code 2.1.208", "stdin", "haiku"):
            self.assertIn(needle, flat, f"evidence missing: {needle!r}")
        # The one real smoke, quoted exactly.
        self.assertIn(SMOKE_MARKER, text)
        self.assertIn("PURE", text)
        self.assertIn(SMOKE_COST, text)
        # The budget was a smoke-test fixture, never a normal default.
        self.assertIn(SMOKE_BUDGET_FLAG, text)
        self.assertIn("冒烟测试的固定参数", flat)

    def test_audience_covers_fit_and_non_fit(self):
        flat = _norm(self.read())
        for needle in ("orchestrator", "hermes",
                       "不能替代 claude", "随手聊两句"):
            self.assertIn(needle, flat, f"audience wording missing: {needle!r}")

    def test_current_limits_are_honest(self):
        flat = _norm(self.read())
        for needle in ("公开 beta", "fleet scheduler", "同一 uid",
                       "进程的命令行", "配置全靠手动",
                       "claude code 2.1.208"):
            self.assertIn(needle, flat, f"limit missing: {needle!r}")

    def test_readme_links_the_validation_record(self):
        self.assertIn("docs/VALIDATION.md", self.read())

    def test_readme_makes_no_marketing_claims(self):
        plain = self.read().replace("**", "").lower()
        flat = " ".join(plain.split())
        for banned in ("production-ready", "production ready",
                       "testimonial", "battle-tested", "blazing"):
            self.assertNotIn(banned, flat, f"marketing claim: {banned!r}")
        self.assertNotRegex(plain, r"\bbest\b",
                            "superlative 'best' is banned")

    def test_readme_avoids_translated_marketing_chinese(self):
        # The Chinese must read like a developer wrote it: no marketing
        # words, no translation-tone boilerplate.
        flat = _norm(self.read())
        for banned in ("赋能", "无缝", "重磅", "最佳实践", "一站式",
                       "完整生命周期", "可复现证据", "它想解决的问题",
                       "操作者", "技术 beta"):
            self.assertNotIn(banned, flat,
                             f"translated-marketing wording: {banned!r}")


class TestOneWatchFollowLifecycle(unittest.TestCase):
    """Beginner docs teach exactly one `watch --manifest ... --follow`
    that exits at the lane's terminal state — never repeated `--once`
    scans. The deep reference still documents every watch mode."""

    def docs(self):
        # (name, text, terminal-state needle) — the README says it in
        # Chinese, the Quickstart still in English.
        return (("README.md", (REPO / "README.md").read_text("utf-8"),
                 "终态"),
                ("docs/QUICKSTART.md", QUICKSTART.read_text("utf-8"),
                 "terminal state"))

    def test_beginner_docs_watch_with_follow_not_once(self):
        for name, text, terminal in self.docs():
            with self.subTest(doc=name):
                self.assertIn("--follow", text,
                              f"{name}: beginner watch must use --follow")
                self.assertNotIn("--once", text,
                                 f"{name}: no repeated --once scans")
                self.assertIn(terminal, _norm(text),
                              f"{name}: watcher must exit at terminal state")

    def test_quickstart_audits_after_the_watcher_exits(self):
        text = QUICKSTART.read_text("utf-8")
        self.assertLess(text.find("--follow"),
                        text.find("fable-session audit"),
                        "audit must come after the one --follow watch")
        self.assertIn("watcher exits", _norm(text))

    def test_reference_still_documents_every_watch_mode(self):
        text = REFERENCE.read_text("utf-8")
        self.assertIn("--once", text)
        self.assertIn("--follow", text)


class TestValidationRecord(unittest.TestCase):
    """docs/VALIDATION.md is the compact, privacy-safe evidence record:
    date, version, scope, results, and explicit limitations — never
    hostnames, usernames, absolute paths, session ids, credentials,
    prompts, or transcript text (the tree-wide scans enforce the leak
    side; these needles enforce the evidence side)."""

    def read(self):
        self.assertTrue(VALIDATION.is_file(), "docs/VALIDATION.md missing")
        return VALIDATION.read_text(encoding="utf-8")

    def test_record_carries_the_exact_smoke_evidence(self):
        text = self.read()
        for needle in ("0.3.0b1", "2.1.208", SMOKE_MARKER, "PURE",
                       SMOKE_COST, SMOKE_BUDGET_FLAG, "Linux"):
            self.assertIn(needle, text, f"evidence missing: {needle!r}")
        flat = _norm(text)
        for needle in ("stdin", "haiku", "smoke-test fixture", "one smoke",
                       "--follow"):
            self.assertIn(needle, flat, f"wording missing: {needle!r}")

    def test_record_names_the_deterministic_gates(self):
        flat = _norm(self.read())
        for needle in ("unit test", "tracked tree", "every tracked blob",
                       "offline", "commit shas", "whitespace"):
            self.assertIn(needle, flat, f"gate missing: {needle!r}")

    def test_record_states_date_and_explicit_limitations(self):
        text = self.read()
        self.assertRegex(text, r"\b2026-\d{2}-\d{2}\b",
                         "the record must carry an ISO date")
        flat = _norm(text)
        self.assertIn("limitations", flat)
        for needle in ("one smoke on one host", "not", "guarantee"):
            self.assertIn(needle, flat)

    def test_record_never_overclaims(self):
        flat = _norm(self.read())
        for banned in ("production-ready", "production ready",
                       "battle-tested"):
            self.assertNotIn(banned, flat, f"overclaim: {banned!r}")
        # Broader claims are allowed only as explicit negations
        # ("not a performance benchmark", "not an adoption signal").
        for word in ("benchmark", "adoption"):
            if word in flat:
                self.assertIn("not a", flat)
                self.assertNotIn(f"proven {word}", flat)

    def test_record_is_tracked_and_linked_from_the_readme(self):
        out = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "docs/VALIDATION.md"],
            cwd=REPO, capture_output=True, text=True,
        )
        self.assertEqual(out.returncode, 0,
                         "docs/VALIDATION.md must be git-tracked")
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/VALIDATION.md", readme)


LINK_RE = re.compile(r"\]\(([^)\s]+)\)")


class TestDocsRelativeLinksResolve(unittest.TestCase):
    """Every relative markdown link in the user-facing docs must resolve
    inside the repository (moving sections must not strand links)."""

    def assert_links_resolve(self, path):
        text = path.read_text(encoding="utf-8")
        for target in LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            rel = target.split("#")[0]
            resolved = (path.parent / rel).resolve()
            self.assertTrue(
                resolved.exists(),
                f"{path.relative_to(REPO)}: broken relative link {target!r}")
            self.assertTrue(
                resolved.is_relative_to(REPO),
                f"{path.name}: link escapes the repo: {target!r}")

    def test_readme_links_resolve(self):
        self.assert_links_resolve(REPO / "README.md")

    def test_quickstart_links_resolve(self):
        self.assert_links_resolve(QUICKSTART)

    def test_reference_links_resolve(self):
        self.assert_links_resolve(REFERENCE)


class TestReferenceDoc(unittest.TestCase):
    """docs/REFERENCE.md carries the deep operator/agent material moved
    out of the README, with every technical contract preserved: payload
    privacy, budget pass-through, usage reporting, audit verdicts, watch
    events, migration, development, and release notes."""

    def read(self):
        self.assertTrue(REFERENCE.is_file(), "docs/REFERENCE.md is missing")
        return REFERENCE.read_text(encoding="utf-8")

    def test_reference_documents_the_payload_created_flag(self):
        self.assertIn("payload_files_created", self.read())

    def test_reference_documents_budget_pass_through(self):
        text = self.read()
        self.assertIn("max_budget_usd", text)
        self.assertIn("--max-budget-usd", text)

    def test_reference_documents_usage_reporting(self):
        text = self.read()
        self.assertIn("total_cost_usd", text)
        self.assertIn("modelUsage", text)

    def test_reference_privacy_contract_matches_the_payload_mechanism(self):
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

    def test_reference_documents_no_fallback_enforcement(self):
        text = self.read()
        self.assertIn("switchModelsOnFlag", text)
        self.assertIn("--fallback-model", text)
        self.assertIn("--dangerously-skip-permissions", text)

    def test_reference_keeps_the_audit_verdicts(self):
        text = self.read()
        for verdict in ("PURE", "MIXED", "UNKNOWN"):
            self.assertIn(verdict, text)

    def test_reference_keeps_the_watch_event_vocabulary(self):
        text = self.read()
        for event in ("refusal_pause", "model_fallback", "permission_block",
                      "completed_error", "completed_ambiguous",
                      "interrupted"):
            self.assertIn(event, text)

    def test_reference_says_the_aliases_are_removed(self):
        text = self.read()
        self.assertIn("claude-context-run", text)  # migration table stays
        self.assertNotIn("will be removed in the release after 0.2.0", text)
        self.assertNotIn("remain installed", text)
        flat_text = " ".join(text.lower().split())
        self.assertIn("removed in 0.3.0b1", flat_text)


class TestQuickstartDoc(unittest.TestCase):
    """docs/QUICKSTART.md walks one safe end-to-end beginner example:
    checkout, registry, repo profile, task file, dry run, launch, one
    watch, one audit — placeholders only, dry-run before launch, no
    bypass flags, no budget cap, pinned Fable 5 high with fallback stop,
    and the manifest flow exactly as the runner prints it."""

    def read(self):
        self.assertTrue(QUICKSTART.is_file(), "docs/QUICKSTART.md is missing")
        return QUICKSTART.read_text(encoding="utf-8")

    def test_quickstart_covers_the_whole_lifecycle_in_order(self):
        text = self.read()
        positions = [text.find(marker) for marker in (
            "git clone",            # checkout
            "projects.toml",        # registry
            "agent-context/profiles",  # repo profile
            "# Task:",              # task file
            "--dry-run",            # dry run first
            "--launch",             # explicit launch
            "fable-session watch",  # one watch
            "fable-session audit",  # one audit
        )]
        self.assertNotIn(-1, positions,
                         f"lifecycle step missing (positions: {positions})")
        self.assertEqual(positions, sorted(positions),
                         "lifecycle steps must appear in beginner order")

    def test_quickstart_pins_fable_5_high_with_fallback_stop(self):
        text = self.read()
        self.assertIn('model = "claude-fable-5"', text)
        self.assertIn('effort = "high"', text)
        self.assertIn('fallback = "stop"', text)

    def test_quickstart_sets_no_budget_cap(self):
        self.assertNotIn("max_budget_usd", self.read())

    def test_quickstart_uses_the_manifest_flow(self):
        text = self.read()
        self.assertIn("manifest.json", text)
        self.assertIn("--manifest", text)

    def test_quickstart_never_launches_claude_raw_or_bypasses(self):
        text = self.read()
        self.assertNotIn("dangerously", text)
        self.assertNotRegex(
            text, r"(?m)^\s*claude(\s|$)",
            "the quickstart must never show a raw `claude` launch — the "
            "runner builds the command")

    def test_quickstart_uses_safe_placeholders_and_no_credentials(self):
        text = self.read()
        self.assertIn("/srv/example-project", text)
        for banned in ("ANTHROPIC_API_KEY=", "export ANTHROPIC"):
            self.assertNotIn(banned, text)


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
    def test_checklist_records_the_post_flip_public_beta_status(self):
        path = REPO / "PUBLIC_RELEASE_CHECKLIST.md"
        self.assertTrue(path.is_file(), "PUBLIC_RELEASE_CHECKLIST.md is missing")
        text = path.read_text(encoding="utf-8").lower()
        for phrase in (
            "license",           # resolved MIT — must stay documented
            "history",           # the old-history warning is permanent
            "export",            # clean-history export resolved + recorded
            "owner",             # owner/URLs resolved — must stay documented
            "visibility",        # resolved: the repository is public
            "vulnerability reporting",  # resolved: enabled and verified
            "branch protection",        # resolved: protected main
            "v0.3.0-beta.1",     # the sole remaining operational action
        ):
            self.assertIn(phrase, text, f"checklist must cover: {phrase}")
        self.assertNotIn(
            "blocked", text,
            "stale BLOCKED status — the source is public and only the "
            "prerelease tag remains",
        )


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

# CI/release-only Python tooling, pinned to the explicitly tested versions.
# Drift is a deliberate re-test, never a silent float.
PINNED_TOOLING = ("PyYAML==6.0.2", "build==1.5.1", "setuptools==83.0.0",
                  "wheel==0.47.0")


def assert_workflow_python_tooling_is_pinned(testcase, text):
    """Every executable pip install/download of an index package must be
    ==-pinned.

    Only executable workflow lines count: YAML comment lines are
    documentation and may legitimately mention floating floors (e.g. the
    pyproject `setuptools>=77` metadata) without installing anything.
    Local paths (dist/*.whl) and flags are exempt; bare requirement names
    or floating specifiers (>=) in executable lines are findings.
    """
    for pin in PINNED_TOOLING:
        testcase.assertIn(pin, text, f"workflow must pin {pin}")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue  # comment/documentation, not an executable spec
        testcase.assertNotIn(
            "setuptools>=", stripped,
            f"floating setuptools specifier must be pinned: {stripped}")
        if "pip install" not in stripped and "pip download" not in stripped:
            continue
        words = stripped.split()
        verb = "install" if "install" in words else "download"
        for word in words[words.index(verb) + 1:]:
            spec = word.strip('"').strip("'")
            if spec.startswith("-") or "/" in spec or not spec:
                continue
            testcase.assertIn(
                "==", spec,
                f"unpinned requirement {spec!r} in workflow line: {stripped}",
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

    def test_top_level_permissions_are_least_privilege(self):
        import yaml

        data = yaml.safe_load(self.read())
        self.assertEqual(
            data.get("permissions"), {"contents": "read"},
            "ci.yml must declare exactly `permissions: contents: read` at "
            "the top level — CI only ever reads the repository",
        )
        for name, job in data["jobs"].items():
            self.assertNotIn(
                "permissions", job,
                f"job '{name}' must not widen the read-only default",
            )

    def test_ci_python_tooling_is_pinned(self):
        assert_workflow_python_tooling_is_pinned(self, self.read())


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

    def test_release_python_tooling_is_pinned(self):
        assert_workflow_python_tooling_is_pinned(self, self.read())

    def test_pypi_publication_stays_out_of_scope(self):
        lowered = self.read().lower()
        for banned in ("pypi", "twine", "gh-action-pypi-publish"):
            self.assertNotIn(banned, lowered)
        self.assertNotIn("github.com/", self.read())


if __name__ == "__main__":
    unittest.main()
