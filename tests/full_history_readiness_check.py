#!/usr/bin/env python3
"""Deterministic FULL-HISTORY public-readiness scan.

Run explicitly (it is intentionally NOT named test_*.py; the unit test
tests/test_full_history_readiness.py exercises it and CI runs it directly):

    python3 tests/full_history_readiness_check.py [repo-path]

Scope and rules:

- walks EVERY commit reachable from HEAD (``git rev-list HEAD``) and scans
  EVERY tracked blob of every revision — a public push publishes the whole
  history, so a scrubbed final tree must never hide a dirty old blob;
- reuses the tracked-tree checker's policy verbatim: the composed
  INTERNAL_NEEDLES, the stale license-placeholder needle, and the
  credential-pattern regexes are imported at runtime from
  ``tests/public_readiness_check.py`` — one policy, two scopes, no drift;
- offline, stdlib-only, deterministic: same history, same verdict;
- unique blobs are scanned once (contents are content-addressed); each
  finding names the blob, one example path, and one example commit;
- undecodable (binary) blobs carry nothing textual to leak-scan and are
  skipped, exactly like the tracked-tree checker.

This is the release gate behind the "one reviewed clean root commit"
claim: run it against the EXACT commit being published (CI checks out the
pushed history with full depth and runs it on every build).

Exit codes: 0 the full reachable history is clean under this policy,
1 findings, 2 execution error (not a git repository, git failure).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = HERE.parent


def _load_policy():
    """Import the tracked-tree checker as a module: one shared policy."""
    spec = importlib.util.spec_from_file_location(
        "public_readiness_check_policy", HERE / "public_readiness_check.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *argv: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), *argv], capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(argv)} failed in {repo}: "
            f"{proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc.stdout


def history_blobs(repo: Path) -> tuple[int, list[tuple[str, str, str]]]:
    """(commit count, [(blob sha, example commit, example path), ...]) for
    every unique tracked blob in every commit reachable from HEAD."""
    commits = _git(repo, "rev-list", "HEAD").decode("ascii").split()
    seen: set[str] = set()
    blobs: list[tuple[str, str, str]] = []
    for commit in commits:
        listing = _git(repo, "ls-tree", "-r", "-z", commit)
        for entry in listing.split(b"\0"):
            if not entry:
                continue
            meta, _, path = entry.partition(b"\t")
            parts = meta.split()
            if len(parts) != 3 or parts[1] != b"blob":
                continue
            sha = parts[2].decode("ascii")
            if sha not in seen:
                seen.add(sha)
                blobs.append((sha, commit, path.decode("utf-8", "replace")))
    return len(commits), blobs


def scan_text(policy, text: str, where: str, findings: list[str]) -> None:
    lowered = text.lower()
    for needle in policy.INTERNAL_NEEDLES:
        if needle.lower() in lowered:
            findings.append(f"{where}: internal identifier {needle!r}")
    if policy.STALE_LICENSE_NEEDLE in lowered:
        findings.append(
            f"{where}: stale license-placeholder wording "
            f"({policy.STALE_LICENSE_NEEDLE!r})"
        )
    for pattern in policy.CREDENTIAL_RES:
        if pattern.search(text):
            findings.append(
                f"{where}: credential-shaped literal "
                f"(pattern {pattern.pattern[:24]}...)"
            )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    repo = Path(argv[0]).resolve() if argv else DEFAULT_REPO
    policy = _load_policy()

    findings: list[str] = []
    try:
        commit_count, blobs = history_blobs(repo)
        for sha, commit, path in blobs:
            raw = _git(repo, "cat-file", "blob", sha)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue  # binary blob: nothing textual to leak-scan
            scan_text(
                policy, text,
                f"blob {sha[:12]} (e.g. {path} @ {commit[:12]})",
                findings,
            )
    except RuntimeError as exc:
        print(f"full_history_readiness_check: error: {exc}", file=sys.stderr)
        return 2

    coverage = f"({commit_count} commits, {len(blobs)} unique blobs scanned"
    if findings:
        print(f"FULL-HISTORY READINESS: FAIL {coverage})")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    print(f"FULL-HISTORY READINESS: PASS {coverage}; every blob of every "
          "reachable revision is clean under the tracked-tree policy)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
