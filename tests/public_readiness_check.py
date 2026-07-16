#!/usr/bin/env python3
"""Deterministic public-readiness check for the CURRENT tracked tree.

Run explicitly (it is intentionally NOT named test_*.py; the unit test
tests/test_public_readiness.py invokes it and CI runs it directly):

    python3 tests/public_readiness_check.py

Scope and rules:

- scans ONLY git-tracked files (``git ls-files``) — untracked/ignored
  residue is out of scope here and covered by the release process;
- offline, stdlib-only, deterministic: same tree, same verdict;
- INTERNAL IDENTIFIERS (private hosts, project names, VPS lanes, plan and
  gate artifact paths) fail the check in ANY tracked file, with no
  exemptions. The needles are composed from fragments below so this
  checker can hunt them without containing them — never inline the real
  values in this file or any other tracked file;
- CREDENTIAL-SHAPED LITERALS fail the check in ANY tracked file, with no
  exemptions either. The detector regexes (here and in
  ``src/fable_session/config.py``) and the synthetic secret fixtures in
  the tests are composed from fragments at runtime, so no tracked file
  contains a credential-shaped literal — never inline one;
- verifies the fixed naming decisions (distribution ``fable-session``,
  import package ``fable_session``, exactly the canonical CLI — the three
  deprecated 0.1 aliases were removed in 0.3.0b1 — and NEVER ``fs``);
- verifies the RESOLVED license state: ``LICENSE`` is the standard MIT
  text with the exact ``Copyright (c) 2026 AskClaw contributors`` line,
  ``pyproject.toml`` metadata says MIT, and the official project URLs
  point exactly at https://github.com/getaskclaw/fable-session. The old
  license-placeholder wording (composed below so this file never contains
  it) must never come back in ANY tracked file;
- verifies README/PUBLIC_RELEASE_CHECKLIST.md/SECURITY.md identify MIT,
  the official repository URL, and GitHub private vulnerability reporting
  truthfully. The official repository is PUBLIC, holds exactly the
  independently reviewed clean history, and has private vulnerability
  reporting enabled and verified, so stale wording claiming it is
  uncreated or private fails, a stale BLOCKED release status fails,
  transient wording pinning a momentary state (empty / commitless /
  zero-ref claims) fails, SECURITY must not condition its reporting
  channel on a future publication, and the checklist must keep: its
  source-is-public status, the dirty-history warning (the ORIGINAL
  pre-export working history must never be pushed publicly), the checked
  records of the reviewed clean root commit, the visibility flip, the
  reporting enablement, and branch protection, the named full-history
  scan gate, and a checked record of the shipped v0.3.0-beta.1
  prerelease (tag pushed, release workflow succeeded, GitHub prerelease
  live at its releases/tag URL) with NO unchecked operational action
  left — package-index publication stays out of scope;
- verifies the README notices and the guardrail files exist. The README
  is the Simplified-Chinese landing page, so its prose needles are
  Chinese; exact commands, flags, URLs, evidence strings, and the
  verbatim English ``Session paused`` transcription stay untranslated;
- verifies the beginner-first README contract: the plain-words
  explanation (本地 Python 工具 for the Claude Code CLI — 不是模型,
  不是 Anthropic 的产品), the preserved ``Session paused``
  screenshot at docs/assets/fable-5-session-paused.jpg with its visible
  message transcribed as indexable plain English text, the Chinese
  no-bypass wording right after it, and working links to
  docs/QUICKSTART.md and docs/REFERENCE.md (both must exist);
- verifies the evidence-first README contract: explicit why-try /
  why-trust / audience / current-limits sections, backed
  only by verified evidence (the deterministic gates plus the one real
  Linux / Claude Code 2.1.208 smoke), honest audience and limits
  wording, a link to the privacy-safe docs/VALIDATION.md record (which
  must exist and carry the smoke evidence), no marketing superlatives,
  and a beginner lifecycle of exactly one ``watch --follow`` that exits
  at the terminal state (never repeated ``--once`` scans) in README and
  Quickstart.

Exit codes: 0 ready (current tree only — git HISTORY is explicitly not
covered and must not be pushed publicly; see PUBLIC_RELEASE_CHECKLIST.md),
1 findings, 2 execution error.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# --- resolved license/URL decisions (fixed; drift is a finding) -------------

OFFICIAL_REPO_URL = "https://github.com/getaskclaw/fable-session"
# The live prerelease (tag pushed, release workflow succeeded): release
# docs must record it at exactly this URL and never regress to
# pending-tag wording. Package-index publication stays out of scope.
RELEASE_URL = OFFICIAL_REPO_URL + "/releases/tag/v0.3.0-beta.1"
EXPECTED_PROJECT_URLS = {
    "Homepage": OFFICIAL_REPO_URL,
    "Repository": OFFICIAL_REPO_URL,
    "Issues": OFFICIAL_REPO_URL + "/issues",
}
MIT_COPYRIGHT_LINE = "Copyright (c) 2026 AskClaw contributors"
MIT_REQUIRED_PHRASES = (
    "MIT License",
    "Permission is hereby granted, free of charge",
    "The above copyright notice and this permission notice",
    'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND',
)

# The resolved-blocker wording, composed so no tracked file (this one
# included) ever contains it literally. Case-insensitive, tree-wide for the
# placeholder word; the "not yet decided" word is checked per-document in
# check_docs (it is ordinary English elsewhere in code comments).
STALE_LICENSE_NEEDLE = "propri" + "etary"
STALE_BLOCKER_WORD = "undec" + "ided"

# The repository at OFFICIAL_REPO_URL exists (public); release docs
# claiming it is uncreated — or conditioning SECURITY's reporting channel
# on a future publication — are stale. Composed so no tracked file
# contains the phrases literally; docs wrap lines, so these needles are
# matched against whitespace-normalized text (see _flat).
STALE_UNCREATED_NEEDLES = (
    "not been " + "created",
    "not yet " + "created",
    "not " + "created yet",
)
STALE_FUTURE_PUBLICATION_NEEDLE = "once the repository is " + "published"

# The repository is PUBLIC since the visibility flip (recorded, with the
# reporting and branch-protection gates, in PUBLIC_RELEASE_CHECKLIST.md).
# Release docs regressing to the pre-flip private state are stale.
# Composed so no tracked file contains the claims literally; matched
# whitespace-normalized.
STALE_PRIVATE_NEEDLES = (
    "official private " + "repository",
    "repository is " + "private",
    "while the repository is " + "private",
    "still " + "private",
)

# Transient truths must never be pinned in release docs: the moment the
# reviewed clean-history root is pushed, any claim that the repository is
# empty, has no commits, or has zero refs becomes false. Composed so no
# tracked file contains the claims literally; matched whitespace-normalized.
TRANSIENT_EMPTY_NEEDLES = (
    "empty " + "repository",
    "repository " + "is empty",
    "contains no " + "commits",
    "zero " + "refs",
)

# --- internal identifiers: composed, case-insensitive, no exemptions -------

INTERNAL_NEEDLES = (
    "compute" + "box",                 # internal host user/home
    "b" + "deeper",                    # internal project name
    "aq" + "ua",                       # internal project name
    "yr" + "1s",                       # internal VPS lane name
    "26" + "427",                      # internal host number
    "26" + "425",                      # internal host number
    "26" + "430",                      # internal host number
    "tail" + "744929",                 # internal tailnet name
    "/26" + "07",                      # internal work-area directory
    "CLAUDE_CONTEXT" + "_TOOLS_PLAN",  # private plan path
    "CCT_" + "CRITICAL_AUDIT",         # private gate artifact
    "CCT_" + "PATH_HARDENING",         # private gate artifact
)

# --- credential-shaped literals ---------------------------------------------

# Patterns are composed so their own sources never literal-match a scan of
# this file.
CREDENTIAL_RES = tuple(
    re.compile(pattern)
    for pattern in (
        r"\bAK" + r"IA[0-9A-Z]{16}\b",                  # AWS access key id
        r"\bgh" + r"p_[A-Za-z0-9]{36}\b",               # GitHub classic PAT
        r"\bgithub" + r"_pat_[A-Za-z0-9_]{20,}\b",      # GitHub fine-grained PAT
        r"\bsk-" + r"ant-[A-Za-z0-9_-]{8,}",            # Anthropic-style key
        r"-----BEGIN" + r" [A-Z ]*PRIVATE KEY-----",    # PEM private key
        # Assignment-shaped credentials. The negative lookahead exempts
        # exactly the GitHub Actions permission GRANTS (`id-token: write`,
        # `token: read`, `token: none`) that release workflows legitimately
        # declare — a grant keyword is not a credential value; any other
        # value after these keys still fails the scan.
        r"(?i)\b(passw" + r"ord|passwd|secret|token|api[_-]?key)"
        r"\s*[=:]\s*(?!(?:write|read|none)\b)\S+",
    )
)

def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True,
        check=True,
    ).stdout
    return [name for name in out.split("\0") if name]


def check_tree_text(findings: list[str]) -> None:
    for name in tracked_files():
        path = REPO / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable: nothing textual to leak-scan
        lowered = text.lower()
        for needle in INTERNAL_NEEDLES:
            if needle.lower() in lowered:
                findings.append(f"{name}: internal identifier {needle!r}")
        if STALE_LICENSE_NEEDLE in lowered:
            findings.append(
                f"{name}: stale license-placeholder wording "
                f"({STALE_LICENSE_NEEDLE!r}) — the license is MIT"
            )
        for pattern in CREDENTIAL_RES:
            match = pattern.search(text)
            if match:
                findings.append(
                    f"{name}: credential-shaped literal "
                    f"(pattern {pattern.pattern[:24]}...)"
                )


def check_naming(findings: list[str]) -> None:
    try:
        data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        findings.append(f"pyproject.toml unreadable: {exc}")
        return
    project = data.get("project", {})
    if project.get("name") != "fable-session":
        findings.append("pyproject.toml: distribution name is not fable-session")
    if project.get("version") != "0.3.0b1":
        findings.append("pyproject.toml: version is not 0.3.0b1")
    for alias in ("claude-context-run", "claude-context-audit-models",
                  "claude-session-watchdog"):
        if alias in project.get("scripts", {}):
            findings.append(
                f"pyproject.toml: removed deprecated alias {alias!r} is back"
            )
    scripts = project.get("scripts", {})
    if "fable-session" not in scripts:
        findings.append("pyproject.toml: canonical fable-session script missing")
    if "fs" in scripts or any(name.strip() == "fs" for name in scripts):
        findings.append("pyproject.toml: an fs console script must never ship")
    for value in scripts.values():
        if not value.startswith("fable_session."):
            findings.append(
                f"pyproject.toml: script target {value!r} is outside fable_session"
            )
    if not (REPO / "src" / "fable_session" / "__init__.py").is_file():
        findings.append("src/fable_session import package missing")
    if (REPO / "src" / "claude_context_tools").exists():
        findings.append("old src/claude_context_tools package still present")

    # The license decision is RESOLVED: MIT, in the current SPDX expression
    # form (PEP 639) with explicit license files. Anything else is drift,
    # not a new decision.
    if project.get("license") != "MIT":
        findings.append("pyproject.toml: license metadata is not the SPDX "
                        "expression 'MIT'")
    if project.get("license-files") != ["LICENSE"]:
        findings.append("pyproject.toml: license-files must be ['LICENSE']")
    if project.get("dependencies", []) != []:
        findings.append("pyproject.toml: runtime dependencies must stay "
                        "empty (stdlib only)")
    if project.get("urls") != EXPECTED_PROJECT_URLS:
        findings.append(
            "pyproject.toml: project URLs must be exactly the official "
            f"homepage/repository at {OFFICIAL_REPO_URL} and its /issues path"
        )


def check_license(findings: list[str]) -> None:
    path = REPO / "LICENSE"
    if not path.is_file():
        findings.append("LICENSE missing — the resolved license is MIT")
    else:
        text = path.read_text(encoding="utf-8")
        for phrase in MIT_REQUIRED_PHRASES:
            if phrase not in text:
                findings.append(f"LICENSE: standard MIT phrase missing: {phrase!r}")
        if MIT_COPYRIGHT_LINE not in text:
            findings.append(
                f"LICENSE: exact copyright line missing: {MIT_COPYRIGHT_LINE!r}"
            )
        if "@" in text:
            findings.append("LICENSE: must not contain an email/contact address")
    for name in ("LICENSE.md", "LICENSE.txt", "COPYING"):
        if (REPO / name).exists():
            findings.append(f"{name} must not exist beside the canonical LICENSE")


def _flat(text: str) -> str:
    """Lowercase with all whitespace (including line wraps) collapsed."""
    return " ".join(text.lower().split())


def _checklist_items(text: str) -> list[str]:
    """Checklist entries ('- [x] …'/'- [ ] …') with their indented
    continuation lines flattened onto one string each."""
    items: list[list[str]] = []
    current: list[str] | None = None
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


def _check_repo_claims(name: str, text: str, findings: list[str]) -> None:
    flattened = _flat(text)
    for needle in STALE_UNCREATED_NEEDLES:
        if needle in flattened:
            findings.append(
                f"{name}: stale claim that the official repository is "
                f"uncreated ({needle!r}) — it exists (public)"
            )
    for needle in STALE_PRIVATE_NEEDLES:
        if needle in flattened:
            findings.append(
                f"{name}: stale claim that the official repository is "
                f"private ({needle!r}) — it is public"
            )
    for needle in TRANSIENT_EMPTY_NEEDLES:
        if needle in flattened:
            findings.append(
                f"{name}: transient claim about the official repository's "
                f"momentary state ({needle!r}) — the approved clean-root "
                "push would falsify it; keep durable wording"
            )


def check_docs(findings: list[str]) -> None:
    """README/checklist/SECURITY must identify MIT and the official URL
    truthfully, keep the dirty-history warning and the source-is-public
    status, record the resolved visibility/reporting/branch-protection
    gates, record the shipped v0.3.0-beta.1 prerelease as a checked item
    with no unchecked operational action left, and never reintroduce the
    resolved license blocker, a BLOCKED status, or a stale
    repository-is-uncreated/-private claim. The README states the
    public/reporting/prerelease facts in its Chinese landing-page
    wording."""
    readme = REPO / "README.md"
    if readme.is_file():
        text = readme.read_text(encoding="utf-8")
        if "MIT" not in text or OFFICIAL_REPO_URL not in text:
            findings.append(
                "README.md: must identify the MIT license and the official "
                "repository URL"
            )
        if STALE_BLOCKER_WORD in text.lower():
            findings.append(
                "README.md: reintroduces the resolved license blocker wording"
            )
        if "仓库已公开" not in _flat(text):
            findings.append(
                "README.md: must state that the official repository is "
                "public (仓库已公开)"
            )
        if "private vulnerability reporting 已开启" not in _flat(text):
            findings.append(
                "README.md: must state that GitHub private vulnerability "
                "reporting is enabled on the official repository "
                "(private vulnerability reporting 已开启)"
            )
        if RELEASE_URL not in text:
            findings.append(
                "README.md: must link the live v0.3.0-beta.1 GitHub "
                f"prerelease at exactly {RELEASE_URL}"
            )
        if "blocked" in text.lower():
            findings.append(
                "README.md: stale claim that public release is blocked — "
                "the source-level public-beta gates are complete"
            )
        _check_repo_claims("README.md", text, findings)

    checklist = REPO / "PUBLIC_RELEASE_CHECKLIST.md"
    if checklist.is_file():
        text = checklist.read_text(encoding="utf-8")
        lowered = text.lower()
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- [ ]") and "license" in stripped.lower():
                findings.append(
                    "PUBLIC_RELEASE_CHECKLIST.md: reintroduces an unchecked "
                    f"license blocker: {stripped!r}"
                )
        if STALE_BLOCKER_WORD in lowered:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: reintroduces the resolved "
                "license blocker wording"
            )
        if OFFICIAL_REPO_URL not in text:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: official repository URL missing"
            )
        if "never be pushed" not in lowered:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: the dirty-history warning "
                "(existing history must never be pushed publicly) is gone"
            )
        if "blocked" in lowered:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: stale BLOCKED release status "
                "— the source is public and the v0.3.0-beta.1 prerelease "
                "shipped"
            )
        if RELEASE_URL not in text:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: must record the live "
                f"v0.3.0-beta.1 GitHub prerelease at exactly {RELEASE_URL}"
            )
        if "the source is public" not in _flat(text):
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: the canonical post-flip "
                "status ('the source is PUBLIC') is missing"
            )
        _check_repo_claims("PUBLIC_RELEASE_CHECKLIST.md", text, findings)
        if "full_history_readiness_check" not in text:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: the full-history scan gate "
                "(tests/full_history_readiness_check.py, run on the exact "
                "release commit) is gone"
            )
        items = _checklist_items(text)
        unchecked = [_flat(item) for item in items
                     if item.startswith("- [ ]")]
        checked = [_flat(item) for item in items
                   if item.startswith("- [x]")]
        # The visibility flip, the post-flip reporting enablement, and
        # branch protection are RESOLVED: each must be recorded as a
        # checked item, and none may regress to an unchecked blocker.
        for phrase in ("visibility", "vulnerability reporting",
                       "branch protection"):
            if not any(phrase in item for item in checked):
                findings.append(
                    "PUBLIC_RELEASE_CHECKLIST.md: no checked item records "
                    f"the resolved {phrase!r} gate — the flip and its "
                    "post-flip settings are complete and must stay recorded"
                )
        # The v0.3.0-beta.1 prerelease shipped (tag pushed, release
        # workflow succeeded, GitHub prerelease live): it must stay
        # recorded as a checked item, and no unchecked operational
        # action may remain.
        if unchecked:
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: no unchecked operational "
                "action may remain — the v0.3.0-beta.1 prerelease "
                f"shipped; stale unchecked items: {unchecked}"
            )
        if not any("v0.3.0-beta.1" in item and "prerelease tag" in item
                   for item in checked):
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: no checked item records the "
                "shipped v0.3.0-beta.1 prerelease tag and its GitHub "
                "prerelease"
            )
        if not any("official repository" in item
                   and "reviewed clean root commit" in item
                   for item in checked):
            findings.append(
                "PUBLIC_RELEASE_CHECKLIST.md: no checked item records that "
                "the official repository holds the one reviewed "
                "clean root commit"
            )

    security = REPO / "SECURITY.md"
    if security.is_file():
        text = security.read_text(encoding="utf-8")
        if "private vulnerability reporting" not in text.lower():
            findings.append(
                "SECURITY.md: GitHub private vulnerability reporting missing"
            )
        if OFFICIAL_REPO_URL not in text:
            findings.append("SECURITY.md: official repository URL missing")
        _check_repo_claims("SECURITY.md", text, findings)
        if STALE_FUTURE_PUBLICATION_NEEDLE in _flat(text):
            findings.append(
                "SECURITY.md: reporting must not be conditioned on a future "
                "publication — the repository exists; describe the Security "
                "tab and what to do if the button is absent"
            )


def check_notices(findings: list[str]) -> None:
    readme = (REPO / "README.md")
    if not readme.is_file():
        findings.append("README.md missing")
        return
    text = readme.read_text(encoding="utf-8")
    plain = text.replace("**", "").lower()
    if "非官方" not in plain or "与 anthropic 无关" not in plain:
        findings.append("README.md: unaffiliated notice missing "
                        "(非官方 / 与 Anthropic 无关)")
    if "不绕过任何安全机制" not in plain:
        findings.append("README.md: does-not-bypass-safeguards notice "
                        "missing (不绕过任何安全机制)")
    for path in ("SECURITY.md", "PUBLIC_RELEASE_CHECKLIST.md",
                 ".github/workflows/ci.yml"):
        if not (REPO / path).is_file():
            findings.append(f"{path} missing")
    check_beginner_readme(findings, text, plain)
    check_evidence_readme(findings, text, plain)
    check_lifecycle_docs(findings, text)
    check_validation_record(findings)


def check_beginner_readme(findings: list[str], text: str,
                          plain: str) -> None:
    """Beginner-first landing-page contract: plain-words Chinese
    explanation, the preserved Session paused screenshot with its exact
    English transcription kept indexable, explicit Chinese no-bypass
    behavior, and links into docs/."""
    flat = " ".join(plain.split())
    for needle in ("本地 python 工具", "不是模型",
                   "不是 anthropic 的产品"):
        if needle not in flat:
            findings.append(
                f"README.md: beginner explanation missing ({needle!r})")
    screenshot = "docs/assets/fable-5-session-paused.jpg"
    if screenshot not in text:
        findings.append(
            "README.md: the Session paused screenshot "
            f"({screenshot}) is not referenced")
    for needle in ("session paused",
                   "fable 5's safeguards flagged this message",
                   "1. switch to opus 4.8",
                   "2. edit prompt and retry with fable 5"):
        if needle not in flat:
            findings.append(
                "README.md: indexable Session paused transcription "
                f"missing ({needle!r})")
    for needle in ("不会继续已暂停的运行",
                   "不会切换模型",
                   "真实的暂停会被记录"):
        if needle not in flat:
            findings.append(
                f"README.md: no-bypass behavior wording missing ({needle!r})")
    for link in ("docs/QUICKSTART.md", "docs/REFERENCE.md"):
        if link not in text:
            findings.append(f"README.md: link to {link} missing")
    for path in ("docs/QUICKSTART.md", "docs/REFERENCE.md", screenshot):
        if not (REPO / path).is_file():
            findings.append(f"{path} missing")


def check_evidence_readme(findings: list[str], text: str,
                          plain: str) -> None:
    """Evidence-first README contract: explicit why-try / why-trust /
    audience / limits sections backed only by verified evidence, a link
    to the privacy-safe validation record, and no marketing claims in
    either language. Prose needles are Chinese; evidence strings
    (marker, cost, flags, versions) stay verbatim."""
    flat = " ".join(plain.split())
    for heading in ("## 为什么值得一试", "## 凭什么信它",
                    "## 适合谁", "## 目前的限制"):
        if heading not in text:
            findings.append(
                f"README.md: evidence section heading missing ({heading!r})")
    # Why try it? — the practical gain, without promising pause avoidance.
    for needle in ("每次拼出同样的简报", "锁定", "不自动 fallback",
                   "自己的 manifest", "不保证"):
        if needle not in flat:
            findings.append(
                f"README.md: why-try wording missing ({needle!r})")
    # Why trust it? — only the verified evidence.
    for needle in ("500+", "受保护", "标准库",
                   "每一个可达的", "离线", "commit sha",
                   "--max-budget-usd 0.5", "冒烟测试的固定参数",
                   "$0.15400099999999997", "haiku", "claude code 2.1.208"):
        if needle not in flat:
            findings.append(
                f"README.md: verified-evidence wording missing ({needle!r})")
    if "FABLE_BETA1_SMOKE_OK" not in text:
        findings.append(
            "README.md: the exact smoke marker FABLE_BETA1_SMOKE_OK missing")
    if "PURE" not in text:
        findings.append("README.md: the audited PURE verdict is missing")
    # Audience: who it is for, who it is not for.
    for needle in ("orchestrator", "hermes", "不能替代 claude",
                   "随手聊两句"):
        if needle not in flat:
            findings.append(
                f"README.md: audience wording missing ({needle!r})")
    # Current limits: honest edges of the public beta.
    for needle in ("公开 beta", "fleet scheduler", "同一 uid",
                   "进程的命令行", "配置全靠手动"):
        if needle not in flat:
            findings.append(
                f"README.md: current-limits wording missing ({needle!r})")
    if "docs/VALIDATION.md" not in text:
        findings.append("README.md: link to docs/VALIDATION.md missing")
    for banned in ("production-ready", "production ready",
                   "赋能", "无缝", "重磅", "最佳实践",
                   "完整生命周期", "可复现证据"):
        if banned in flat:
            findings.append(
                f"README.md: unverified marketing claim ({banned!r})")
    if re.search(r"\bbest\b", plain):
        findings.append("README.md: superlative 'best' is banned")


def check_lifecycle_docs(findings: list[str], readme_text: str) -> None:
    """Beginner lifecycle: exactly one ``watch --follow`` that exits at
    the lane's terminal state — never repeated ``--once`` scans — in the
    README and the Quickstart. The deep reference still documents every
    watch mode and is out of scope here."""
    docs = [("README.md", readme_text, "终态")]
    quickstart = REPO / "docs" / "QUICKSTART.md"
    if quickstart.is_file():
        docs.append(("docs/QUICKSTART.md",
                     quickstart.read_text(encoding="utf-8"),
                     "terminal state"))
    for name, text, terminal in docs:
        if "--follow" not in text:
            findings.append(
                f"{name}: the beginner watch lifecycle must use one "
                "`watch --manifest ... --follow`")
        if "--once" in text:
            findings.append(
                f"{name}: beginner docs must not teach repeated --once "
                "scans — one --follow watcher exits at the terminal state")
        if terminal not in _flat(text):
            findings.append(
                f"{name}: must say the watcher exits at the terminal "
                f"state ({terminal!r})")


def check_validation_record(findings: list[str]) -> None:
    """docs/VALIDATION.md: the compact, privacy-safe evidence record for
    the one real smoke and the deterministic release gates — with the
    smoke facts, the budget-fixture honesty, and explicit limitations."""
    path = REPO / "docs" / "VALIDATION.md"
    if not path.is_file():
        findings.append("docs/VALIDATION.md missing")
        return
    text = path.read_text(encoding="utf-8")
    flat = _flat(text)
    for needle in ("0.3.0b1", "2.1.208", "FABLE_BETA1_SMOKE_OK", "PURE",
                   "$0.15400099999999997", "--max-budget-usd 0.5"):
        if needle not in text:
            findings.append(
                f"docs/VALIDATION.md: evidence field missing ({needle!r})")
    for needle in ("limitations", "smoke-test fixture", "haiku", "stdin",
                   "one smoke"):
        if needle not in flat:
            findings.append(
                f"docs/VALIDATION.md: required wording missing ({needle!r})")
    for banned in ("production-ready", "production ready"):
        if banned in flat:
            findings.append(
                f"docs/VALIDATION.md: unverified claim ({banned!r})")


def main() -> int:
    findings: list[str] = []
    try:
        check_tree_text(findings)
    except subprocess.CalledProcessError as exc:
        print(f"public_readiness_check: error: git ls-files failed: {exc}",
              file=sys.stderr)
        return 2
    check_naming(findings)
    check_license(findings)
    check_docs(findings)
    check_notices(findings)
    if findings:
        print("PUBLIC READINESS: FAIL (current tracked tree)")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    print("PUBLIC READINESS: PASS (current tracked tree only — license is "
          "MIT; git history is covered separately by "
          "tests/full_history_readiness_check.py, and the ORIGINAL "
          "pre-export working history must not be pushed publicly)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
