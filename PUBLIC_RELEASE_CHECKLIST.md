# Public release checklist

**Status: public release is BLOCKED.** Every unchecked item below is an
independent blocker. Do not publish a package or flip the repository
public until all of them are resolved and re-verified.

## Resolved

- [x] **License: RESOLVED — MIT.** `LICENSE` contains the standard MIT
      license text (`Copyright (c) 2026 AskClaw contributors`) and
      `pyproject.toml` metadata carries the SPDX expression `MIT` with
      `license-files = ["LICENSE"]`. The old placeholder wording must
      never come back; `tests/public_readiness_check.py` fails the tree
      if it does.
- [x] **Owner and URLs: RESOLVED.** The official repository location is
      `https://github.com/getaskclaw/fable-session`; `pyproject.toml`
      carries the homepage/repository/issues URLs. The CI and release
      workflows stay deliberately URL-free.
- [x] **Clean-history export and independent review: RESOLVED.** The
      official private repository now holds exactly one independently
      reviewed clean root commit (`4ead2832…`, the reviewed 0.2.0 tree,
      produced as an orphan export). The full-history reference scan
      reports zero hits on that history, and this checkout's `origin`
      remote is a read-only local bundle of that same reviewed root —
      release work builds on top of it, never beside it.

## Standing warning — the OLD history

The ORIGINAL pre-export working history (the private development
repository this project was extracted from) still contains removed
internal paths, hostnames, and project names. That history must
**never be pushed** publicly, mirrored, or attached to the official
repository. Only the reviewed clean root commit and commits reviewed on top
of it may ever be published; `tests/full_history_readiness_check.py`
verifies exactly that property on the history that is actually being
published.

## Remaining blockers

- [ ] **Repository visibility: still private — flipping public is the
      deliberate final step.** While the repository is private, finish
      all remaining code, history, and test work (the 0.3.0b1 release
      candidate included) and re-run every verification below on the
      exact release commit. Only after everything passes is the
      repository made public.
- [ ] **Enable and verify private vulnerability reporting — immediately
      AFTER the repository becomes public.** GitHub private vulnerability
      reporting is a setting for public repositories, so it cannot be
      switched on while the repository is private and no step may claim
      otherwise. The moment the repository goes public, enable the
      setting and verify that the "Report a vulnerability" button appears
      under the repository's Security tab, so `SECURITY.md`'s reporting
      path is actually usable from the first public minute.

## Pre-publication verification (on the exact release commit)

- [ ] `python3 -m compileall -q src tests` passes.
- [ ] `python3 -m unittest discover -s tests` passes.
- [ ] `python3 tests/public_readiness_check.py` exits 0 on the exact tree
      being published.
- [ ] `python3 tests/full_history_readiness_check.py` exits 0 on the
      exact history being published (every tracked blob of every commit
      reachable from the release commit).
- [ ] `python3 tests/offline_install_smoke.py` passes.
- [ ] `python3 -m build` produces the `0.3.0b1` wheel and sdist; the
      wheel installs into a fresh environment and answers
      `fable-session --version`.
- [ ] `git diff --check "$(git hash-object -t tree /dev/null)" HEAD`
      reports no whitespace errors.
- [ ] The prerelease tag name is `v0.3.0-beta.1` (distribution version
      `0.3.0b1`); `release.yml` enforces this fail-closed via
      `tests/release_tag_check.py` (only the canonical tag for the
      checked-out package version may release), re-runs these
      gates, builds the artifacts, generates `SHA256SUMS`, attests build
      provenance, and creates a GitHub prerelease. Package-index
      publication stays out of scope for this prerelease.
