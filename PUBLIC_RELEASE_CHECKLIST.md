# Public release checklist

**Status: the source is PUBLIC and the `v0.3.0-beta.1` prerelease is
out.** The official repository at
`https://github.com/getaskclaw/fable-session` is public, every
source-level public-beta gate below is resolved on the reviewed history
ending at merge commit `efff5724` (PR #1, the 0.3.0b1 release
candidate), and the `v0.3.0-beta.1` prerelease tag was pushed after the
release-status PR (PR #2) merged and protected-main CI passed on merge
commit `181d3215`. The GitHub prerelease at
https://github.com/getaskclaw/fable-session/releases/tag/v0.3.0-beta.1
points at that merge commit and carries the wheel, sdist, `SHA256SUMS`,
and source archives. Package-index publication stays out of scope for
this prerelease.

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
      official repository holds exactly one independently reviewed clean
      root commit (`4ead2832…`, the reviewed 0.2.0 tree, produced as an
      orphan export) with only reviewed release work on top of it. The
      full-history reference scan reports zero hits on every commit
      reachable from merge commit `efff5724` — the exact history that
      was published.
- [x] **Repository visibility: RESOLVED — public.** All code, history,
      and test work (the 0.3.0b1 release candidate included) was
      finished and re-verified on the release history first; the
      repository was then made public as the deliberate final step.
      Public `main` is exactly the reviewed history ending at merge
      commit `efff5724`.
- [x] **Private vulnerability reporting: RESOLVED — enabled and
      verified.** Enabled immediately after the visibility flip (it is a
      public-repository setting and could not be switched on earlier);
      the "Report a vulnerability" button is confirmed visible under the
      repository's Security tab, so `SECURITY.md`'s reporting path has
      been usable from the first public minute.
- [x] **Branch protection: RESOLVED.** `main` is protected: release
      work lands only through pull requests with the CI gates required
      to pass (PR #1 merged that way), never through direct pushes.
- [x] **Prerelease tag and GitHub prerelease: RESOLVED.** The
      `v0.3.0-beta.1` prerelease tag (distribution version `0.3.0b1`)
      was pushed only after the release-status PR merged and
      protected-main CI passed on merge commit `181d3215`. `release.yml`
      enforced the canonical tag fail-closed via
      `tests/release_tag_check.py`, re-ran the release gates, built the
      artifacts, generated `SHA256SUMS`, attested build provenance, and
      created the GitHub prerelease at
      https://github.com/getaskclaw/fable-session/releases/tag/v0.3.0-beta.1
      with the wheel, sdist, `SHA256SUMS`, and source archives.
      Package-index publication stays out of scope for this prerelease.

## Standing warning — the OLD history

The ORIGINAL pre-export working history (the private development
repository this project was extracted from) still contains removed
internal paths, hostnames, and project names. That history must
**never be pushed** publicly, mirrored, or attached to the official
repository. Only the reviewed clean root commit and commits reviewed on top
of it may ever be published; `tests/full_history_readiness_check.py`
verifies exactly that property on the history that is actually being
published.

## Pre-publication verification (on the exact release commit)

Every verification below ran on merge commit `efff5724` — locally on
this checkout and green in CI on public `main`; protected-main CI
re-runs the same gates on every pull request, this status PR included:

- [x] `python3 -m compileall -q src tests` passes.
- [x] `python3 -m unittest discover -s tests` passes (all unit tests,
      including the offline real-Claude evidence contracts — unit tests
      never call the Claude API; the tested real-host combination stays
      documented in the README as Linux with Claude Code 2.1.208).
- [x] `python3 tests/public_readiness_check.py` exits 0 on the exact tree
      being published.
- [x] `python3 tests/full_history_readiness_check.py` exits 0 on the
      exact history being published (every tracked blob of every commit
      reachable from the release commit).
- [x] `python3 tests/offline_install_smoke.py` passes.
- [x] `python3 -m build` produces the `0.3.0b1` wheel and sdist; the
      wheel installs into a fresh environment and answers
      `fable-session --version` (verified in CI on public `main`).
- [x] `git diff --check "$(git hash-object -t tree /dev/null)" HEAD`
      reports no whitespace errors.
