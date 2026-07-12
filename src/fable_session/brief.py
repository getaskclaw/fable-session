"""Bounded context brief generation (Task 3).

The brief is a short, deterministic system prompt built from the repo profile
and a per-run task file. It always starts with the profile's truthful product
sentence and stays under the profile's ``max_brief_bytes``.

Task file format (markdown):

    # Task: optional title
    ## Goal
    One short paragraph.
    ## Checks
    - bullet per required check
    ## Boundaries
    - bullet per boundary
    ## Report
    - bullet per report element
    ## Docs            (optional)
    - repo-relative/or/absolute/path.md

Goal, Checks, Boundaries, and Report are required. Docs entries must be bare
paths — canonical docs are referenced, never copied wholesale into the brief.
"""

from __future__ import annotations

import importlib.resources
import re
from dataclasses import dataclass
from pathlib import Path

from .config import Profile, ProjectConfig, find_secret_markers


class BriefError(ValueError):
    """The task file or generated brief violates the brief contract."""


# The default template is package data, so installed distributions render
# briefs without the source checkout. See default_template_text().
_TEMPLATE_RESOURCE = ("templates", "bounded-worker.md")

REQUIRED_SECTIONS = ("goal", "checks", "boundaries", "report")
KNOWN_SECTIONS = REQUIRED_SECTIONS + ("docs",)

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(.+?)\s*$")
# A docs entry must look like a single path, not prose or pasted content.
_DOC_PATH_RE = re.compile(r"^[A-Za-z0-9_.~/-]+$")
_MAX_DOC_PATH_LEN = 240


@dataclass(frozen=True)
class TaskSpec:
    title: str
    goal: str
    checks: tuple[str, ...]
    boundaries: tuple[str, ...]
    report: tuple[str, ...]
    docs: tuple[str, ...]


def _check_for_secrets(text: str, what: str) -> None:
    markers = find_secret_markers(text)
    if markers:
        raise BriefError(
            f"{what} contains secret-shaped content ({markers[0]}); "
            "remove credentials before building a brief"
        )


def parse_task_file(path: Path) -> TaskSpec:
    """Read *path* exactly once and parse it.

    Callers that also need the raw task payload (e.g. the runner's ``-p``
    argument) must do the single read themselves and call
    :func:`parse_task_text` on that text — re-reading the file after the
    secret scan would reopen the safe-first/secret-second TOCTOU.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise BriefError(f"task file not found: {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise BriefError(f"cannot read task file {path}: {exc}") from exc
    return parse_task_text(text, path)


def parse_task_text(text: str, origin: Path | str) -> TaskSpec:
    """Parse task markdown that was already read exactly once.

    Parsing and secret scanning operate on this same immutable *text*; the
    caller must use the identical text for hashing and the Claude payload.
    *origin* is used only for error messages.
    """
    path = origin
    _check_for_secrets(text, f"task file {path}")

    title = ""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            name = heading.group(1).strip().lower()
            if name in sections:
                raise BriefError(f"task file {path}: duplicate section '## {name}'")
            if name not in KNOWN_SECTIONS:
                raise BriefError(
                    f"task file {path}: unknown section '## {name}' "
                    f"(known sections: {', '.join(KNOWN_SECTIONS)})"
                )
            current = sections.setdefault(name, [])
            continue
        if line.startswith("# ") and current is None:
            title = line[2:].strip()
            continue
        if current is not None:
            current.append(line)

    for name in REQUIRED_SECTIONS:
        if name not in sections or not "".join(sections[name]).strip():
            raise BriefError(f"task file {path}: missing required section '## {name}'")

    def bullets(name: str) -> tuple[str, ...]:
        items = tuple(
            m.group(1)
            for raw in sections.get(name, [])
            if (m := _BULLET_RE.match(raw.strip()))
        )
        if name in REQUIRED_SECTIONS and not items:
            raise BriefError(
                f"task file {path}: section '## {name}' must contain '-' bullet items"
            )
        return items

    goal = " ".join(part.strip() for part in sections["goal"] if part.strip())
    checks = bullets("checks")
    boundaries = bullets("boundaries")
    report = bullets("report")

    docs = bullets("docs") if "docs" in sections else ()
    for doc in docs:
        if len(doc) > _MAX_DOC_PATH_LEN or not _DOC_PATH_RE.match(doc):
            raise BriefError(
                f"task file {path}: docs entry {doc[:80]!r} is not a bare path; "
                "reference canonical docs by path, do not copy their contents"
            )

    return TaskSpec(
        title=title,
        goal=goal,
        checks=checks,
        boundaries=boundaries,
        report=report,
        docs=docs,
    )


def _bullet_block(items: tuple[str, ...]) -> str:
    return "\n".join(f"- {item}" for item in items) if items else "- (none)"


def default_template_text() -> str:
    """Read the packaged bounded-worker template via importlib.resources.

    Works identically from the source tree and from an installed
    distribution; there is no dependency on the checkout's directory layout.
    """
    resource = importlib.resources.files(__package__).joinpath(
        *_TEMPLATE_RESOURCE
    )
    try:
        return resource.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise BriefError(
            f"packaged brief template not found: {'/'.join(_TEMPLATE_RESOURCE)}"
            " (broken installation?)"
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise BriefError(
            f"cannot read packaged brief template "
            f"{'/'.join(_TEMPLATE_RESOURCE)}: {exc}"
        ) from exc


def render_brief(
    project: ProjectConfig,
    profile: Profile,
    task: TaskSpec,
    template_path: Path | None = None,
) -> str:
    """Render the bounded brief; deterministic for identical inputs."""
    if template_path is None:
        template = default_template_text()
    else:
        # Read first, classify after: an is_file() precheck would race with
        # deletion/permission changes and leak a raw OSError traceback.
        try:
            template = template_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise BriefError(f"brief template not found: {template_path}") from None
        except (OSError, UnicodeDecodeError) as exc:
            raise BriefError(
                f"cannot read brief template {template_path}: {exc}"
            ) from exc

    work_area = (
        f"{project.repo} (allowed roots: "
        + ", ".join(profile.allowed_roots)
        + ")"
    )
    brief = template.format(
        product=profile.product,
        goal=task.goal,
        work_area=work_area,
        checks=_bullet_block(task.checks),
        boundaries=_bullet_block(task.boundaries),
        report=_bullet_block(task.report),
        docs=_bullet_block(task.docs),
    ).strip() + "\n"

    if not brief.startswith(profile.product):
        raise BriefError("brief template must begin with the product sentence")

    _check_for_secrets(brief, "generated brief")

    size = len(brief.encode("utf-8"))
    if size > profile.max_brief_bytes:
        raise BriefError(
            f"generated brief is {size} bytes, exceeding max_brief_bytes="
            f"{profile.max_brief_bytes}; shorten the task file"
        )
    return brief
