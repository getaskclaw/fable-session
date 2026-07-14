#!/usr/bin/env python3
"""Fail-closed prerelease tag <-> package-version consistency gate.

Deterministic, dependency-free (stdlib only): a plain beta package version
``X.Y.ZbN`` maps to exactly one release tag ``vX.Y.Z-beta.N`` (so
``0.3.0b1`` releases only from ``v0.3.0-beta.1``). Every other version
shape — finals, rc/alpha/dev/post suffixes, non-canonical numbers — is
refused outright: this gate never guesses a mapping it was not taught, and
extending it (e.g. for a first final release) is a deliberate, tested code
change. Run by ``release.yml`` before any gate, build, or publish step:

    python3 tests/release_tag_check.py --tag "$GITHUB_REF_NAME"
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Canonical plain-beta version: no leading zeros, no epoch, no rc/alpha/
# dev/post/local suffixes. fullmatch() only — nothing may trail.
_BETA_VERSION_RE = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)b(0|[1-9]\d*)"
)


class ReleaseTagError(ValueError):
    """The tag/version pair cannot be proven consistent; refuse to release."""


def expected_tag(version: str) -> str:
    """The single tag allowed to release ``version``; fail closed otherwise."""
    if not isinstance(version, str) or not _BETA_VERSION_RE.fullmatch(version):
        raise ReleaseTagError(
            f"unsupported package version {version!r}: this gate maps only "
            "canonical plain-beta versions (X.Y.ZbN) to their one release "
            "tag (vX.Y.Z-beta.N); extend the mapping deliberately (with "
            "tests) before tagging anything else"
        )
    major, minor, patch, beta = _BETA_VERSION_RE.fullmatch(version).groups()
    return f"v{major}.{minor}.{patch}-beta.{beta}"


def read_package_version(pyproject_path: Path | None = None) -> str:
    path = Path(pyproject_path) if pyproject_path else REPO / "pyproject.toml"
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ReleaseTagError(f"cannot read {path}: {exc}") from exc
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        raise ReleaseTagError(f"{path} declares no project.version string")
    return version


def check_tag(tag: str, version: str) -> str:
    allowed = expected_tag(version)
    if tag != allowed:
        raise ReleaseTagError(
            f"refusing to release: tag {tag!r} does not match package "
            f"version {version!r}; only tag {allowed!r} may release it"
        )
    return allowed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="release_tag_check",
        description="Fail-closed prerelease tag/package-version gate.",
    )
    parser.add_argument("--tag", required=True,
                        help="the pushed tag name (e.g. $GITHUB_REF_NAME)")
    parser.add_argument("--pyproject", type=Path,
                        help="override pyproject.toml path (tests only)")
    args = parser.parse_args(argv)
    try:
        version = read_package_version(args.pyproject)
        check_tag(args.tag, version)
    except ReleaseTagError as exc:
        print(f"release tag gate: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"release tag gate: OK — tag {args.tag} is the one canonical "
          f"release tag for package version {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
