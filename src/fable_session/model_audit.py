"""``fable-session audit``: post-run model-purity audit CLI.

Audits one completed Claude Code JSONL transcript against the requested
model and reports observed message models, the final response model,
auxiliary ``modelUsage`` models, fallback/refusal evidence, and a
PURE/MIXED/UNKNOWN verdict (see ``jsonl.py`` for the evidence rules).
Generic by design: it works for any registered project.

Input modes (mutually exclusive):

- ``--transcript /abs/session.jsonl --requested-model <model>``
- ``--manifest /abs/manifest.json`` — reads the runner manifest's ``model``
  and ``expected_transcript_path``; the manifest is never mutated.

Every input path must be an absolute, existing regular file; symlinks are
rejected rather than followed. Output is ``--format text`` (default) or
``json``; neither ever contains prompts, result text, tool payloads, or any
other transcript content, and the JSON object carries no paths.

Exit codes: 0 PURE, 1 MIXED, 2 UNKNOWN or any usage/file/manifest error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import jsonl


class ModelAuditError(ValueError):
    """The audit cannot run on safe, validated inputs."""


PROG = "fable-session audit"
LEGACY_PROG = "claude-context-audit-models"


_EXIT_CODES = {jsonl.VERDICT_PURE: 0, jsonl.VERDICT_MIXED: 1, jsonl.VERDICT_UNKNOWN: 2}


def _validated_input_file(raw: str, label: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise ModelAuditError(f"{label} path must be absolute, got '{raw}'")
    if path.is_symlink():
        raise ModelAuditError(
            f"{label} path {path} is a symlink; symlinks are not followed — "
            "pass the real file path"
        )
    if not path.is_file():
        raise ModelAuditError(f"{label} path {path} is not an existing regular file")
    return path


def _load_manifest_inputs(manifest_path: Path) -> tuple[Path, str]:
    """Read (transcript path, requested model) from a runner manifest."""
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ModelAuditError(f"cannot read manifest {manifest_path}: {exc}") from exc
    try:
        manifest = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ModelAuditError(f"manifest {manifest_path} is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ModelAuditError(f"manifest {manifest_path} is not a JSON object")
    model = manifest.get("model")
    if not isinstance(model, str) or not model:
        raise ModelAuditError(
            f"manifest {manifest_path} has no non-empty string 'model'"
        )
    transcript_raw = manifest.get("expected_transcript_path")
    if not isinstance(transcript_raw, str) or not transcript_raw:
        raise ModelAuditError(
            f"manifest {manifest_path} has no non-empty string "
            "'expected_transcript_path'"
        )
    return _validated_input_file(transcript_raw, "manifest transcript"), model


def _parse_args(argv: list[str] | None, prog: str = PROG) -> argparse.Namespace:
    description = (
        "Audit a completed Claude Code JSONL transcript for model purity "
        "(PURE=0, MIXED=1, UNKNOWN/error=2)."
    )
    if prog == LEGACY_PROG:
        description += (
            " This command name is a deprecated compatibility alias of "
            "'fable-session audit', retained for one migration release."
        )
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument(
        "--transcript", help="absolute path to the session JSONL transcript"
    )
    parser.add_argument(
        "--requested-model", help="model the run requested (with --transcript)"
    )
    parser.add_argument(
        "--manifest",
        help="absolute path to a run manifest.json written by "
        "'fable-session run' (alternative to --transcript/--requested-model; "
        "old claude-context-run 0.1.x manifests are accepted too)",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output format"
    )
    return parser.parse_args(argv)


def _resolve_inputs(args: argparse.Namespace) -> tuple[Path, str]:
    explicit = args.transcript is not None or args.requested_model is not None
    if args.manifest is not None and explicit:
        raise ModelAuditError(
            "--manifest and --transcript/--requested-model are mutually exclusive"
        )
    if args.manifest is not None:
        return _load_manifest_inputs(_validated_input_file(args.manifest, "manifest"))
    if args.transcript is None or args.requested_model is None:
        raise ModelAuditError(
            "provide either --manifest or both --transcript and --requested-model"
        )
    if not args.requested_model.strip():
        raise ModelAuditError("--requested-model must be a non-empty model name")
    return _validated_input_file(args.transcript, "transcript"), args.requested_model


def render_text(audit: dict, transcript: Path) -> str:
    def dash(value) -> str:
        return str(value) if value not in (None, "") else "—"

    observed = audit["observed_message_models"]
    observed_text = (
        " ".join(f"{model}={count}" for model, count in observed.items()) or "—"
    )
    result = audit["result"] or {}
    lines = [
        f"verdict: {audit['verdict']}",
        f"requested model: {audit['requested_model']}",
        f"observed message models (unique ids): {observed_text}",
        f"synthetic messages: {audit['synthetic_message_count']}",
        f"final response model: {dash(audit['final_response_model'])}",
        f"auxiliary models (result modelUsage): "
        f"{', '.join(audit['auxiliary_models']) or '—'}",
        f"fallback/refusal events: {audit['fallback_event_count']}"
        + (
            f" (models: {', '.join(audit['fallback_models'])})"
            if audit["fallback_models"]
            else ""
        ),
        f"evidence complete: {'yes' if audit['evidence_complete'] else 'no'}",
        f"reason codes: {', '.join(audit['reason_codes']) or '—'}",
        f"result: subtype={dash(result.get('subtype'))} "
        f"is_error={dash(result.get('is_error'))} "
        f"stop_reason={dash(result.get('stop_reason'))}",
        f"session ids: {', '.join(audit['session_ids']) or '—'}",
        f"transcript: {transcript}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None, prog: str = PROG) -> int:
    try:
        args = _parse_args(argv, prog)
    except SystemExit as exc:  # argparse usage error (2) or --help (0)
        return int(exc.code or 0)
    try:
        transcript, requested_model = _resolve_inputs(args)
        try:
            audit = jsonl.audit_transcript(transcript, requested_model)
        except (OSError, ValueError, RecursionError) as exc:
            raise ModelAuditError(
                f"cannot audit transcript {transcript}: {exc}"
            ) from exc
    except ModelAuditError as exc:
        print(f"{prog}: error: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(audit, indent=2))
    else:
        print(render_text(audit, transcript))
    return _EXIT_CODES[audit["verdict"]]


def legacy_main(argv: list[str] | None = None) -> int:
    """Deprecated ``claude-context-audit-models`` compatibility alias (one
    migration release only): identical flags and behavior under the old
    command name."""
    return main(argv, prog=LEGACY_PROG)


if __name__ == "__main__":
    sys.exit(main())
