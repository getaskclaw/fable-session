#!/usr/bin/env python3
"""Offline install smoke for fable-session (Task 8 slice).

Run explicitly (it is intentionally NOT named test_*.py, so unittest
discovery skips it — it builds a venv and takes seconds):

    python3 tests/offline_install_smoke.py

What it proves, using only disposable paths under /tmp and no network:

- ``python3 -m venv`` plus ``pip install --no-build-isolation --no-deps
  --no-index`` installs the project into a disposable venv. The build
  backend (setuptools >= 77, required for the PEP 639 SPDX license
  metadata) is seeded offline — with highest precedence from an explicitly
  pre-seeded wheelhouse named by ``FABLE_SESSION_WHEELHOUSE`` (prepared in
  an earlier, clearly network-allowed CI step), otherwise from wheels
  already on the host (distro /usr/share/python-wheels or an ensurepip
  bundle) — never from an index during the install phase. No uv, no
  uv.lock.
- The installed package contains ``templates/bounded-worker.md`` as
  importable resource data, byte-identical to the source copy.
- The installed canonical ``fable-session`` command answers ``--help``
  (listing run, audit, and watch) and each subcommand answers ``--help``
  from a working directory outside the checkout; the three deprecated 0.1
  compatibility aliases (``claude-context-run``,
  ``claude-context-audit-models``, ``claude-session-watchdog``) are GONE —
  removed in 0.3.0b1 after their one migration release — and no ``fs``
  command is installed.
- The installed runner performs one real dry-run against fully temporary
  sanitized fixtures: exit 0, a truthful ``status: dry-run`` manifest,
  model fallback disabled, no tmux session or Claude process started, and
  no task/brief text leaked to stdout or the manifest.

Everything under /tmp is removed afterwards. Exit 0 on success, 1 on the
first failed check.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Offline sources for the build backend, in glob form. Only wheels already
# present on the host are ever used; nothing is downloaded.
_BACKEND_WHEEL_GLOBS = (
    "/usr/share/python-wheels/{name}-*.whl",
    "/usr/lib/python3*/ensurepip/_bundled/{name}-*.whl",
    str(Path.home() / ".local/share/uv/python/*/lib/python3*"
        "/ensurepip/_bundled/{name}-*.whl"),
)


def _wheel_version(path: str) -> tuple[int, ...]:
    version = Path(path).name.split("-")[1]
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def _find_host_wheels(name: str) -> list[str]:
    found: list[str] = []
    for pattern in _BACKEND_WHEEL_GLOBS:
        found.extend(glob.glob(pattern.format(name=name)))
    return sorted(set(found), key=_wheel_version)


# Explicit pre-seeded wheelhouse (CI): a directory containing a
# setuptools>=77 wheel, prepared by an earlier step that IS allowed to use
# the network. The smoke's own install phase never touches an index.
WHEELHOUSE_ENV = "FABLE_SESSION_WHEELHOUSE"

# PEP 639 (SPDX `license = "MIT"` + `license-files`) needs setuptools>=77.
_MIN_BACKEND = (77,)


def backend_seed_wheels() -> list[str]:
    """Pick one PEP-639-capable setuptools wheel for the offline venv.

    Precedence: the explicitly pre-seeded ``FABLE_SESSION_WHEELHOUSE``
    directory, then wheels already on the host. There is no silent online
    fallback: with nothing suitable available offline, the smoke fails
    with instructions instead of touching an index.
    """
    wheelhouse = os.environ.get(WHEELHOUSE_ENV)
    if wheelhouse:
        candidates = sorted(
            glob.glob(os.path.join(wheelhouse, "setuptools-*.whl")),
            key=_wheel_version,
        )
        modern = [w for w in candidates if _wheel_version(w) >= _MIN_BACKEND]
        if not modern:
            raise SystemExit(
                f"FAIL: {WHEELHOUSE_ENV}={wheelhouse} contains no "
                f"setuptools>={_MIN_BACKEND[0]} wheel "
                f"(found: {[Path(c).name for c in candidates] or 'none'})"
            )
        return [modern[-1]]
    setuptools_wheels = _find_host_wheels("setuptools")
    modern = [w for w in setuptools_wheels if _wheel_version(w) >= _MIN_BACKEND]
    if modern:
        return [modern[-1]]
    raise SystemExit(
        f"FAIL: no offline PEP-639-capable setuptools>={_MIN_BACKEND[0]} "
        f"wheel on this host (found: "
        f"{[Path(w).name for w in setuptools_wheels] or 'none'}); pre-seed "
        f"one in a network-allowed step and point {WHEELHOUSE_ENV} at it, "
        "e.g. python3 -m pip download --dest <dir> --no-deps 'setuptools>=77'"
    )

SENTINEL = "CANARY-SENTINEL-MUST-NOT-LEAK-7f3a"

TASK_MD = textwrap.dedent(
    f"""\
    # Task: sanitized install smoke fixture

    ## Goal
    Exercise a dry run from an installed package; marker {SENTINEL}.

    ## Checks
    - no real work: this fixture only proves the dry-run contract

    ## Boundaries
    - temporary fixture only; never launched

    ## Report
    - manifest facts only
    """
)

PROFILE_TOML = textwrap.dedent(
    """\
    version = 1
    product = "Sanitized fixture product for the install smoke."
    context_mode = "append"
    max_brief_bytes = 2048
    allowed_roots = ["src"]
    """
)


def sh(argv, cwd, env=None, expect=0):
    proc = subprocess.run(
        [str(a) for a in argv], cwd=str(cwd), env=env,
        capture_output=True, text=True,
    )
    if proc.returncode != expect:
        raise SystemExit(
            f"FAIL: {' '.join(str(a) for a in argv)}\n"
            f"exit {proc.returncode} (expected {expect})\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def check(cond, message):
    if not cond:
        raise SystemExit(f"FAIL: {message}")
    print(f"  ok: {message}")


def tmux_sessions():
    """Best-effort tmux session snapshot; None when no server/binary."""
    if shutil.which("tmux") is None:
        return None
    proc = subprocess.run(
        ["tmux", "list-sessions"], capture_output=True, text=True
    )
    return proc.stdout if proc.returncode == 0 else None


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cct-install-smoke-", dir="/tmp") as tmp:
        base = Path(tmp)
        outside_cwd = base / "outside"
        outside_cwd.mkdir()
        # Clean environment for everything installed: no checkout on any path.
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)

        print("== build/install into a disposable offline venv ==")
        # Install from a pristine copy so pip's in-tree build (build/,
        # *.egg-info) can never dirty the checkout.
        srccopy = base / "srccopy"
        srccopy.mkdir()
        shutil.copytree(REPO / "src", srccopy / "src",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(REPO / "pyproject.toml", srccopy / "pyproject.toml")
        shutil.copy2(REPO / "README.md", srccopy / "README.md")
        # license-files = ["LICENSE"]: the wheel must really ship it.
        shutil.copy2(REPO / "LICENSE", srccopy / "LICENSE")

        venv = base / "venv"
        sh([sys.executable, "-m", "venv", venv], cwd=base, env=env)
        pip = venv / "bin" / "pip"
        vpython = venv / "bin" / "python"

        # Seed the build backend offline from host wheels;
        # --no-build-isolation means the environment must provide setuptools.
        seeds = backend_seed_wheels()
        print(f"  backend seed wheels: {[Path(s).name for s in seeds]}")
        sh([pip, "install", "--quiet", "--no-index", *seeds],
           cwd=base, env=env)
        sh([pip, "install", "--quiet", "--no-index", "--no-build-isolation",
            "--no-deps", srccopy], cwd=base, env=env)
        check(not (REPO / "uv.lock").exists(), "no uv.lock was created")

        print("== packaged template resource ==")
        proc = sh(
            [vpython, "-c",
             "import importlib.resources, sys\n"
             "r = importlib.resources.files('fable_session')"
             ".joinpath('templates', 'bounded-worker.md')\n"
             "sys.exit(0 if r.is_file() else 3)\n"],
            cwd=outside_cwd, env=env,
        )
        check(proc.returncode == 0,
              "installed package contains templates/bounded-worker.md")
        proc = sh(
            [vpython, "-c",
             "from fable_session import brief\n"
             "import sys; sys.stdout.write(brief.default_template_text())\n"],
            cwd=outside_cwd, env=env,
        )
        source_template = (
            REPO / "src/fable_session/templates/bounded-worker.md"
        ).read_text(encoding="utf-8")
        check(proc.stdout == source_template,
              "installed default_template_text() matches the source template")

        print("== installed distribution metadata ==")
        proc = sh(
            [vpython, "-c",
             "from importlib.metadata import distribution\n"
             "dist = distribution('fable-session')\n"
             "print(dist.version)\n"
             "print(dist.metadata['License-Expression'])\n"],
            cwd=outside_cwd, env=env,
        )
        version_line, license_line = proc.stdout.splitlines()[:2]
        check(version_line == "0.3.0b1",
              f"installed distribution version is 0.3.0b1 (got {version_line})")
        check(license_line == "MIT",
              "installed metadata carries the SPDX License-Expression MIT")

        print("== installed console commands respond to --help ==")
        proc = sh([venv / "bin" / "fable-session", "--version"],
                  cwd=outside_cwd, env=env)
        check("0.3.0b1" in proc.stdout,
              "fable-session --version reports 0.3.0b1")
        proc = sh([venv / "bin" / "fable-session", "--help"],
                  cwd=outside_cwd, env=env)
        for word in ("fable-session", "run", "audit", "watch"):
            check(word in proc.stdout,
                  f"fable-session --help lists '{word}'")
        for sub in ("run", "audit", "watch"):
            proc = sh([venv / "bin" / "fable-session", sub, "--help"],
                      cwd=outside_cwd, env=env)
            check(f"fable-session {sub}" in proc.stdout,
                  f"fable-session {sub} --help names itself")
        for cmd in ("claude-context-run", "claude-context-audit-models",
                    "claude-session-watchdog"):
            check(not (venv / "bin" / cmd).exists(),
                  f"removed 0.1 alias {cmd} is not installed (0.3.0b1 "
                  "dropped it after its one migration release)")
        check(not (venv / "bin" / "fs").exists(),
              "no 'fs' command was installed")

        print("== real dry-run against sanitized temporary fixtures ==")
        fixture_repo = base / "fixture-repo"
        (fixture_repo / "agent-context" / "profiles").mkdir(parents=True)
        (fixture_repo / "agent-context/profiles/fable-5.toml").write_text(
            PROFILE_TOML, encoding="utf-8")
        task_path = base / "task.md"
        task_path.write_text(TASK_MD, encoding="utf-8")
        fake_claude = base / "claude"
        marker = base / "claude-executed.marker"
        fake_claude.write_text(
            f"#!/bin/sh\ntouch {marker}\nexit 0\n", encoding="utf-8")
        fake_claude.chmod(0o755)
        registry = base / "projects.toml"
        registry.write_text(textwrap.dedent(
            f"""\
            [project.smokecanary]
            repo = "{fixture_repo}"
            profile = "agent-context/profiles/fable-5.toml"
            model = "claude-fable-5"
            effort = "high"
            fallback = "stop"
            permission_mode = "acceptEdits"
            tmux_prefix = "smoke-"
            """), encoding="utf-8")
        state_dir = base / "state"

        tmux_before = tmux_sessions()
        proc = sh(
            [venv / "bin" / "fable-session", "run",
             "--project", "smokecanary",
             "--task", task_path,
             "--registry", registry,
             "--state-dir", state_dir,
             "--claude-bin", fake_claude,
             "--dry-run"],
            cwd=outside_cwd, env=env,
        )
        check("mode: dry-run" in proc.stdout, "runner reports dry-run mode")
        check(tmux_sessions() == tmux_before, "tmux session list is unchanged")
        check(not marker.exists(), "the claude binary was never executed")
        check(SENTINEL not in proc.stdout,
              "stdout carries no task text (sentinel absent)")

        manifests = list(state_dir.glob("runs/*/manifest.json"))
        check(len(manifests) == 1, "exactly one run manifest was written")
        manifest_text = manifests[0].read_text(encoding="utf-8")
        manifest = json.loads(manifest_text)
        check(manifest["status"] == "dry-run" and manifest["mode"] == "dry-run",
              "manifest truthfully records status/mode dry-run")
        check(manifest["tmux_session"] is None,
              "manifest records no tmux session")
        check(manifest["fallback"] == "stop"
              and json.loads(manifest["no_fallback_settings"])
              == {"switchModelsOnFlag": False},
              "model fallback is disabled in the manifest")
        check(manifest["model"] == "claude-fable-5",
              "pinned model recorded in the manifest")
        check(SENTINEL not in manifest_text,
              "manifest carries no task text (sentinel absent)")
        check("Sanitized fixture product" not in manifest_text,
              "manifest carries no brief text (product sentence absent)")

    print("PASS: offline install smoke")
    return 0


if __name__ == "__main__":
    sys.exit(main())
