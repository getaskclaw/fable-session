"""Project registry and repo profile parsing (Task 2).

Two TOML inputs feed the runner:

- Host registry (``~/.config/fable-session/projects.toml``): one
  ``[project.<name>]`` table per registered project. Host-local paths live
  here, never in product repos.
- Repo profile (``<repo>/agent-context/profiles/<x>.toml``): repo-owned,
  versioned description of the product and brief limits.

Parsing is strict on purpose: unknown keys, relative repo paths, secret-shaped
values, unsupported versions, and roots that escape the repo all fail before
any Claude command is built.
"""

from __future__ import annotations

import hashlib
import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """A registry or profile is missing, malformed, or unsafe."""


DEFAULT_REGISTRY_PATH = Path.home() / ".config" / "fable-session" / "projects.toml"

SUPPORTED_PROFILE_VERSION = 1
ALLOWED_FALLBACKS = ("stop",)
ALLOWED_EFFORTS = ("low", "medium", "high", "xhigh", "max")
ALLOWED_CONTEXT_MODES = ("append", "replace")
# Effective permission policy is explicit and allowlisted; the set mirrors
# the installed Claude Code CLI (2.1.206) --permission-mode choices minus
# bypassPermissions, which is never accepted (see resolve_project).
ALLOWED_PERMISSION_MODES = ("acceptEdits", "auto", "manual", "dontAsk", "plan")
MIN_BRIEF_BYTES = 256
MAX_BRIEF_BYTES = 16384

PROJECT_KEYS = (
    "repo", "profile", "model", "effort", "fallback", "permission_mode",
    "tmux_prefix", "max_budget_usd",
)
# Keys that MAY be absent: 0.2 registries without them stay valid.
OPTIONAL_PROJECT_KEYS = ("max_budget_usd",)
PROFILE_KEYS = ("version", "product", "context_mode", "max_brief_bytes", "allowed_roots")

# Project names become TOML keys, run-id components, and summary text: strict
# allowlist, no separators/dots/whitespace/control characters, max 32 chars.
# Checked with fullmatch(): unlike '$', which matches before one trailing
# newline, the whole string must satisfy the allowlist.
_PROJECT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")

# ':' and '.' are tmux target syntax (session:window.pane) and must never
# appear in session names or prefixes. Checked with fullmatch() on the raw
# TOML value — no whitespace normalization, no trailing-newline tolerance.
_TMUX_PREFIX_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")

# Key names that must never appear in registry or profile files. Config is
# read into prompts and manifests, so credentials are rejected at parse time.
_SECRET_KEY_RE = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|apikey|credential|private[_-]?key)"
)

# Value shapes of well-known credential formats.
_SECRET_VALUE_RES = (
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{32,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S+"),
)


# Canonical `--max-budget-usd` argv shape: plain decimal digits with an
# optional fractional part — never exponents, signs, whitespace, inf, or nan.
_BUDGET_CANONICAL_RE = re.compile(r"[0-9]+(\.[0-9]+)?")


def format_budget_usd(value) -> str:
    """Return the canonical ``--max-budget-usd`` argument for *value*.

    Accepts exactly what :func:`resolve_project` accepts for
    ``max_budget_usd``: a finite positive TOML number (int or float, never
    a bool) whose round-trip form is plain decimal. Anything else raises
    :class:`ConfigError` — validation happens before any Claude command is
    constructed, so an unsafe budget never reaches an argv.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(
            f"max_budget_usd must be a TOML number (integer or float), "
            f"got {value!r}"
        )
    if not math.isfinite(value):
        raise ConfigError(f"max_budget_usd must be finite, got {value!r}")
    if value <= 0:
        raise ConfigError(f"max_budget_usd must be positive, got {value!r}")
    canonical = str(value) if isinstance(value, int) else repr(value)
    if not _BUDGET_CANONICAL_RE.fullmatch(canonical):
        raise ConfigError(
            f"max_budget_usd {value!r} has no safe plain-decimal "
            f"representation (round-trips as {canonical!r}); use a plain "
            "decimal like 12.5"
        )
    return canonical


def find_secret_markers(text: str) -> list[str]:
    """Return human-readable descriptions of secret-shaped content in *text*."""
    hits: list[str] = []
    for pattern in _SECRET_VALUE_RES:
        if pattern.search(text):
            hits.append(f"value matching /{pattern.pattern}/")
    return hits


@dataclass(frozen=True)
class ProjectConfig:
    name: str
    repo: Path
    profile_relpath: str
    profile_path: Path
    model: str
    effort: str
    fallback: str
    permission_mode: str
    tmux_prefix: str
    # Optional enforceable Claude budget: a validated finite positive TOML
    # number, or None when the registry does not configure one.
    max_budget_usd: int | float | None = None


@dataclass(frozen=True)
class Profile:
    version: int
    product: str
    context_mode: str
    max_brief_bytes: int
    allowed_roots: tuple[str, ...]
    # sha256 of the exact bytes the profile was parsed from; consumers must
    # use this instead of re-reading the file (read-once contract).
    source_sha256: str


def _load_toml(path: Path, what: str) -> dict:
    # Read first, classify after: an is_file() precheck would race with
    # deletion/permission changes and leak a raw OSError traceback.
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{what} not found: {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {what} ({path}): {exc}") from exc
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{what} is not valid TOML ({path}): {exc}") from exc


def _require_str(table: dict, key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: '{key}' must be a non-empty string")
    return value.strip()


def _reject_unknown_and_secret_keys(table: dict, allowed: tuple[str, ...], where: str) -> None:
    for key in table:
        if key not in allowed:
            kind = "secret-like" if _SECRET_KEY_RE.search(key) else "unknown"
            raise ConfigError(
                f"{where}: {kind} key '{key}' is not allowed "
                f"(allowed keys: {', '.join(allowed)})"
            )


def _reject_secret_values(table: dict, where: str) -> None:
    for key, value in table.items():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str):
                markers = find_secret_markers(item)
                if markers:
                    raise ConfigError(
                        f"{where}: '{key}' contains secret-shaped content "
                        f"({markers[0]}); credentials must never appear in config"
                    )


def _validate_relative_root(root: str, repo: Path, where: str) -> str:
    if not isinstance(root, str) or not root.strip():
        raise ConfigError(f"{where}: allowed_roots entries must be non-empty strings")
    root = root.strip()
    candidate = Path(root)
    if candidate.is_absolute() or root.startswith("~"):
        raise ConfigError(f"{where}: allowed root '{root}' must be relative to the repo")
    # resolve() does filesystem I/O: permission failures and symlink loops
    # (PermissionError / RuntimeError) must surface as ConfigError.
    try:
        resolved = (repo / candidate).resolve()
        repo_resolved = repo.resolve()
    except (OSError, RuntimeError) as exc:
        raise ConfigError(
            f"{where}: cannot resolve allowed root '{root}' against {repo}: {exc}"
        ) from exc
    if not resolved.is_relative_to(repo_resolved):
        raise ConfigError(f"{where}: allowed root '{root}' escapes the repo {repo}")
    return root


def _validate_project_name(name: str) -> str:
    if not isinstance(name, str) or not _PROJECT_NAME_RE.fullmatch(name):
        raise ConfigError(
            f"project name {name!r} is not a safe identifier: it must match "
            f"{_PROJECT_NAME_RE.pattern} (letters, digits, '_', '-'; max 32 "
            "chars; no separators, dots, whitespace, or control characters)"
        )
    return name


def resolve_project(name: str, registry_path: Path | None = None) -> ProjectConfig:
    """Load and validate one project entry from the host registry."""
    # Validate the name before any lookup: a hostile name must be rejected
    # even if someone registered it, because it flows into run ids and paths.
    _validate_project_name(name)
    registry_path = registry_path or DEFAULT_REGISTRY_PATH
    data = _load_toml(registry_path, "project registry")

    projects = data.get("project")
    if not isinstance(projects, dict) or not projects:
        raise ConfigError(f"project registry {registry_path} has no [project.<name>] tables")
    if name not in projects:
        known = ", ".join(sorted(projects)) or "(none)"
        raise ConfigError(f"unknown project '{name}' (registered projects: {known})")
    table = projects[name]
    if not isinstance(table, dict):
        raise ConfigError(f"[project.{name}] must be a table")

    where = f"[project.{name}] in {registry_path}"
    _reject_unknown_and_secret_keys(table, PROJECT_KEYS, where)
    for key in PROJECT_KEYS:
        if key not in table and key not in OPTIONAL_PROJECT_KEYS:
            raise ConfigError(f"{where}: missing required key '{key}'")
    _reject_secret_values(table, where)

    repo_str = _require_str(table, "repo", where)
    if not Path(repo_str).is_absolute():
        raise ConfigError(f"{where}: repo path must be absolute, got '{repo_str}'")
    repo = Path(repo_str)
    if not repo.is_dir():
        raise ConfigError(f"{where}: repo directory does not exist: {repo}")

    profile_rel = _require_str(table, "profile", where)
    if Path(profile_rel).is_absolute() or ".." in Path(profile_rel).parts:
        raise ConfigError(
            f"{where}: profile must be a repo-relative path without '..', got '{profile_rel}'"
        )
    profile_path = repo / profile_rel
    if not profile_path.is_file():
        raise ConfigError(f"{where}: profile file does not exist: {profile_path}")
    # resolve() does filesystem I/O: permission failures and symlink loops
    # (PermissionError / RuntimeError) must surface as ConfigError.
    try:
        resolved_profile = profile_path.resolve()
        repo_resolved = repo.resolve()
    except (OSError, RuntimeError) as exc:
        raise ConfigError(
            f"{where}: cannot resolve profile path {profile_path}: {exc}"
        ) from exc
    if not resolved_profile.is_relative_to(repo_resolved):
        raise ConfigError(
            f"{where}: profile '{profile_rel}' resolves outside the repo "
            f"({resolved_profile}); symlinked profiles must stay inside the repo"
        )

    model = _require_str(table, "model", where)
    if any(ch.isspace() for ch in model):
        raise ConfigError(f"{where}: model must not contain whitespace, got '{model}'")

    effort = _require_str(table, "effort", where)
    if effort not in ALLOWED_EFFORTS:
        raise ConfigError(
            f"{where}: effort '{effort}' not in allowed set {ALLOWED_EFFORTS}"
        )

    fallback = _require_str(table, "fallback", where)
    if fallback not in ALLOWED_FALLBACKS:
        raise ConfigError(
            f"{where}: fallback '{fallback}' is not supported; "
            f"MVP allows only {ALLOWED_FALLBACKS} (no automatic model fallback)"
        )

    permission_mode = _require_str(table, "permission_mode", where)
    if permission_mode == "bypassPermissions":
        raise ConfigError(
            f"{where}: permission_mode 'bypassPermissions' is forbidden; "
            "this tool never bypasses permission prompts"
        )
    if permission_mode not in ALLOWED_PERMISSION_MODES:
        raise ConfigError(
            f"{where}: permission_mode '{permission_mode}' not in allowed set "
            f"{ALLOWED_PERMISSION_MODES}"
        )

    # The prefix is validated raw, without _require_str's whitespace
    # normalization: a padded or newline-terminated prefix is rejected, never
    # silently repaired into a different identifier.
    tmux_prefix = table["tmux_prefix"]
    if not isinstance(tmux_prefix, str) or not _TMUX_PREFIX_RE.fullmatch(tmux_prefix):
        raise ConfigError(
            f"{where}: tmux_prefix {tmux_prefix!r} must exactly match "
            f"{_TMUX_PREFIX_RE.pattern} (':' and '.' are tmux target syntax; "
            "whitespace and control characters are rejected)"
        )

    # Optional budget: validated as a finite positive TOML number with a
    # safe canonical decimal form BEFORE any command construction. Absent
    # means no budget flag is ever emitted (recorded truthfully as None).
    max_budget_usd = table.get("max_budget_usd")
    if max_budget_usd is not None:
        try:
            format_budget_usd(max_budget_usd)
        except ConfigError as exc:
            raise ConfigError(f"{where}: {exc}") from None

    return ProjectConfig(
        name=name,
        repo=repo,
        profile_relpath=profile_rel,
        profile_path=resolved_profile,
        model=model,
        effort=effort,
        fallback=fallback,
        permission_mode=permission_mode,
        tmux_prefix=tmux_prefix,
        max_budget_usd=max_budget_usd,
    )


def load_profile(project: ProjectConfig) -> Profile:
    """Load and validate the repo-owned profile for a resolved project.

    The profile file is read exactly once; parsing, validation, and the
    ``source_sha256`` all come from that single immutable text. Consumers
    must never re-read the file (read-once contract).
    """
    try:
        text = project.profile_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"repo profile not found: {project.profile_path}"
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(
            f"cannot read repo profile {project.profile_path}: {exc}"
        ) from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"repo profile is not valid TOML ({project.profile_path}): {exc}"
        ) from exc
    where = f"profile {project.profile_path}"

    _reject_unknown_and_secret_keys(data, PROFILE_KEYS, where)
    for key in PROFILE_KEYS:
        if key not in data:
            raise ConfigError(f"{where}: missing required key '{key}'")
    _reject_secret_values(data, where)

    version = data["version"]
    if not isinstance(version, int) or isinstance(version, bool):
        raise ConfigError(f"{where}: version must be an integer")
    if version != SUPPORTED_PROFILE_VERSION:
        raise ConfigError(
            f"{where}: unsupported config version {version} "
            f"(this build supports version {SUPPORTED_PROFILE_VERSION})"
        )

    product = _require_str(data, "product", where)
    if "\n" in product:
        raise ConfigError(f"{where}: product must be a single truthful sentence (one line)")

    context_mode = _require_str(data, "context_mode", where)
    if context_mode not in ALLOWED_CONTEXT_MODES:
        raise ConfigError(
            f"{where}: context_mode '{context_mode}' not in {ALLOWED_CONTEXT_MODES}"
        )

    max_brief_bytes = data["max_brief_bytes"]
    if not isinstance(max_brief_bytes, int) or isinstance(max_brief_bytes, bool):
        raise ConfigError(f"{where}: max_brief_bytes must be an integer")
    if not MIN_BRIEF_BYTES <= max_brief_bytes <= MAX_BRIEF_BYTES:
        raise ConfigError(
            f"{where}: max_brief_bytes {max_brief_bytes} outside "
            f"[{MIN_BRIEF_BYTES}, {MAX_BRIEF_BYTES}]"
        )

    roots_raw = data["allowed_roots"]
    if not isinstance(roots_raw, list) or not roots_raw:
        raise ConfigError(f"{where}: allowed_roots must be a non-empty list of repo-relative paths")
    roots = tuple(_validate_relative_root(r, project.repo, where) for r in roots_raw)

    return Profile(
        version=version,
        product=product,
        context_mode=context_mode,
        max_brief_bytes=max_brief_bytes,
        allowed_roots=roots,
        source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
