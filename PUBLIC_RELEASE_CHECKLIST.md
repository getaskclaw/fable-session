# Public release checklist

**Status: public release is BLOCKED.** Every unchecked item below is an
independent blocker. Do not push any history, publish a package, or make
the repository public until all of them are resolved and re-verified.

## Blockers

- [x] **License: RESOLVED — MIT.** `LICENSE` contains the standard MIT
      license text (`Copyright (c) 2026 AskClaw contributors`) and
      `pyproject.toml` metadata says MIT. The old placeholder wording must
      never come back; `tests/public_readiness_check.py` fails the tree if
      it does.
- [ ] **Old git history still contains removed internal references.** The
      0.2.0 tree is scrubbed, but earlier commits retain internal paths,
      hostnames, and project names that were removed from the current
      tree. The existing history must therefore **never be pushed
      publicly** as-is. History was intentionally not rewritten in place.
- [ ] **Final clean-history export/review is not complete.** Before any
      push to the official repository, produce a fresh export (e.g. an
      orphan/squashed initial commit of the reviewed tree, or an audited
      filtered history), run the full-history reference scan against the
      export until it reports zero hits, and have the export
      **independently reviewed**. Nothing has been exported, reviewed, or
      pushed yet.
- [x] **Owner and URLs: RESOLVED.** The official repository location is
      `https://github.com/getaskclaw/fable-session`; `pyproject.toml`
      carries the homepage/repository/issues URLs. The CI workflow stays
      deliberately URL-free.
- [x] **Official repository: RESOLVED — exists, private, reserved.** The
      official private repository exists at
      `https://github.com/getaskclaw/fable-session` and is reserved for
      the independently reviewed clean-history root; this checkout
      deliberately configures no remote pointing at it. Its existence
      unblocks nothing below — the export/review and visibility blockers
      stand on their own, and only the reviewed clean-history export may
      ever be pushed to it.
- [ ] **Repository visibility: still private — must stay private.** The
      repository must not be made public (and no package may be
      published) until every other item in this checklist is resolved and
      re-verified. Flipping visibility is the deliberate final step.

## Pre-publication verification (after the blockers are cleared)

- [ ] `python3 -m compileall -q src tests` passes.
- [ ] `python3 -m unittest discover -s tests` passes.
- [ ] `python3 tests/public_readiness_check.py` exits 0 on the exact tree
      being published.
- [ ] Full-history internal-reference scan of the exact history being
      published reports zero hits.
- [ ] `python3 tests/offline_install_smoke.py` passes.
- [ ] GitHub private vulnerability reporting is verified enabled on the
      official repository, so `SECURITY.md`'s reporting path is actually
      usable.
