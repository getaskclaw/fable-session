"""Claude JSONL transcript parsing: model-purity audit (Task 6 slice).

:func:`audit_transcript` streams one completed Claude Code JSONL transcript
and reports which models actually served it, so the runner's pinned-model
*intent* (manifest ``model`` + ``switchModelsOnFlag: false``) can be checked
against observed evidence. This is the narrow delivered slice of Task 6.
:func:`scan_lifecycle` (Task 7) reads the SAME evidence rules for the
exact-lane watchdog (``watchdog.py``), so lifecycle monitoring and the
model audit never disagree about what counts as structured evidence.

Evidence rules (see README for the user-facing contract):

- The file is streamed line by line and never loaded whole. Blank lines are
  tolerated; every non-empty line must be a JSON object.
- Primary evidence is ``message.model`` on assistant entries. Streamed or
  chunked entries are deduplicated by ``message.id``: model counts are unique
  message ids per model. ``<synthetic>`` messages are counted separately and
  never prove a serving model.
- The final response model is the model of the last unique assistant message
  carrying non-empty text content; if it cannot be proven it is ``None``.
- Auxiliary models are top-level result ``modelUsage`` keys that are not also
  observed message models (helper use is reported, not conflated).
- Structured fallback/refusal system events (subtype containing ``fallback``
  or ``refusal``, e.g. ``model_refusal_fallback``) are counted; a serving
  model they identify is recorded in ``fallback_models``.
- Result metadata is restricted to safe fields (subtype, ``is_error``, stop
  reason). The free-text ``result`` field, prompts, message text, and tool
  payloads are never copied into the audit.
- A completed transcript carries exactly one top-level ``type="result"``
  event whose ``subtype`` is ``"success"`` and whose ``is_error`` is the
  boolean ``False``. A missing result (interrupted stream), more than one
  result (concatenated runs — none is silently chosen; ``result`` is
  ``null``), or a single unsuccessful/ambiguous result is an integrity
  failure (``missing_terminal_result`` / ``multiple_terminal_results`` /
  ``unsuccessful_terminal_result``). Completion is never inferred from the
  last text, status events, or anything outside the structured result.
  ``stop_reason`` is reported but not required.
- Session ids are provenance metadata read from the top-level snake_case
  ``session_id`` (real stream-json) or camelCase ``sessionId`` field; equal
  values record once and missing ids never affect the purity verdict.
- Any integrity failure (malformed or non-object line, incomplete trailing
  JSON, model-bearing message without an id, duplicate id with conflicting
  models, one entry carrying two different session-id values) makes
  ``evidence_complete`` false and the verdict ``UNKNOWN``;
  scanning continues where safe so counts stay useful as diagnostics.
  Diagnostics are bounded machine-safe reason codes, never raw lines.

Verdict for requested model ``R``:

- ``PURE``: evidence complete (including exactly one successful terminal
  result), at least one non-synthetic message observed, every observed
  message model and the proven final response model are exactly ``R``, and
  no fallback/refusal event occurred.
- ``MIXED``: complete evidence (same terminal-result requirement) proves a
  non-synthetic message model other than ``R``, or a fallback/refusal event
  identifies a serving model other than ``R``. A later return to ``R``
  stays MIXED.
- ``UNKNOWN``: everything else — integrity failures, including a missing,
  multiple, or unsuccessful terminal result, take precedence over a
  tempting PURE/MIXED conclusion.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

SCHEMA_VERSION = 1
SYNTHETIC_MODEL = "<synthetic>"

VERDICT_PURE = "PURE"
VERDICT_MIXED = "MIXED"
VERDICT_UNKNOWN = "UNKNOWN"

# Integrity reason codes: any of these means the evidence is incomplete.
REASON_MALFORMED_LINE = "malformed_json_line"
REASON_INCOMPLETE_TRAILING = "incomplete_trailing_json"
REASON_NON_OBJECT_LINE = "non_object_line"
REASON_MISSING_MESSAGE_ID = "missing_message_id"
REASON_CONFLICTING_DUPLICATE_ID = "conflicting_duplicate_message_id"
REASON_CONFLICTING_SESSION_IDS = "conflicting_session_id_fields"
REASON_MISSING_TERMINAL_RESULT = "missing_terminal_result"
REASON_MULTIPLE_TERMINAL_RESULTS = "multiple_terminal_results"
REASON_UNSUCCESSFUL_TERMINAL_RESULT = "unsuccessful_terminal_result"
# Optional usage corruption is an integrity failure for the audit: a
# transcript whose structural modelUsage cannot be trusted must never
# falsely prove model purity. A MISSING modelUsage is not corruption —
# usage is simply reported as an explicit null.
REASON_MALFORMED_MODEL_USAGE = "malformed_model_usage"

INTEGRITY_REASONS = frozenset(
    {
        REASON_MALFORMED_LINE,
        REASON_INCOMPLETE_TRAILING,
        REASON_NON_OBJECT_LINE,
        REASON_MISSING_MESSAGE_ID,
        REASON_CONFLICTING_DUPLICATE_ID,
        REASON_CONFLICTING_SESSION_IDS,
        REASON_MISSING_TERMINAL_RESULT,
        REASON_MULTIPLE_TERMINAL_RESULTS,
        REASON_UNSUCCESSFUL_TERMINAL_RESULT,
        REASON_MALFORMED_MODEL_USAGE,
    }
)

# Explanatory reason codes: evidence may be complete yet insufficient.
REASON_SYNTHETIC_ONLY = "synthetic_only_evidence"
REASON_NO_OBSERVED_MODELS = "no_observed_message_models"
REASON_NO_FINAL_RESPONSE = "final_response_model_unproven"
REASON_FALLBACK_UNCLASSIFIED = "fallback_without_serving_model"

# Keys a structured fallback/refusal event may use to name the serving model.
_FALLBACK_MODEL_KEYS = ("model", "fallback_model", "serving_model", "to_model")

# Lifecycle event kinds reported by :func:`scan_lifecycle` (Task 7 watchdog).
LIFECYCLE_FALLBACK = "model_fallback"
LIFECYCLE_REFUSAL_PAUSE = "refusal_pause"
LIFECYCLE_PERMISSION_BLOCK = "permission_block"

# Integrity reasons that taint lifecycle evidence. This is deliberately the
# lifecycle-relevant subset of the audit's integrity codes: message-id
# bookkeeping (missing/conflicting message ids) matters for model purity,
# not for "did this lane structurally pause/fall back/finish".
LIFECYCLE_INTEGRITY_REASONS = frozenset(
    {
        REASON_MALFORMED_LINE,
        REASON_NON_OBJECT_LINE,
        REASON_CONFLICTING_SESSION_IDS,
    }
)


def _nonempty_str(value) -> str | None:
    return value if isinstance(value, str) and value else None


# Bounded usage aggregation: camelCase modelUsage counters -> stable
# snake_case output keys. Counters must be non-negative ints (never bools);
# cost must be a non-negative finite number. Nothing else from modelUsage is
# ever copied out.
_USAGE_COUNT_FIELDS = (
    ("inputTokens", "input_tokens"),
    ("outputTokens", "output_tokens"),
    ("cacheReadInputTokens", "cache_read_input_tokens"),
    ("cacheCreationInputTokens", "cache_creation_input_tokens"),
    ("webSearchRequests", "web_search_requests"),
)


def _aggregate_model_usage(model_usage) -> tuple[dict | None, bool]:
    """Aggregate one result's ``modelUsage`` across models.

    Returns ``(usage, malformed)``: a bounded snake_case aggregate and
    ``False`` when every present field validates; ``(None, True)`` on any
    structural corruption (non-dict shapes, string/boolean/negative
    counters, non-finite or negative cost). Fields absent from an entry are
    tolerated; a missing ``modelUsage`` never reaches this function.
    """
    if not isinstance(model_usage, dict):
        return None, True
    totals: dict = {out_key: 0 for _, out_key in _USAGE_COUNT_FIELDS}
    cost = 0.0
    for entry in model_usage.values():
        if not isinstance(entry, dict):
            return None, True
        for in_key, out_key in _USAGE_COUNT_FIELDS:
            if in_key in entry:
                value = entry[in_key]
                if isinstance(value, bool) or not isinstance(value, int) \
                        or value < 0:
                    return None, True
                totals[out_key] += value
        if "costUSD" in entry:
            value = entry["costUSD"]
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value < 0:
                return None, True
            cost += value
    totals["total_cost_usd"] = cost
    return totals, False


def _has_text_content(message: dict) -> bool:
    """True if the assistant message carries non-empty text content."""
    content = message.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block["text"].strip()
            for block in content
        )
    return False


def scan_lifecycle(path: Path | str) -> dict:
    """Scan one Claude Code JSONL transcript for structured lifecycle facts.

    This is the watchdog's (Task 7) read of the SAME truth model the model
    audit uses — one shared set of evidence rules, never a contradictory
    second one:

    - only structured top-level entries are evidence. Quoted warning text
      inside ordinary assistant/user message content (e.g. a message that
      merely *says* "Session paused") is never an event;
    - ``system`` entries are classified by ``subtype`` substring:
      ``fallback`` -> :data:`LIFECYCLE_FALLBACK` (a subtype naming both a
      refusal and a fallback, e.g. ``model_refusal_fallback``, counts as the
      fallback — the operationally decisive fact is that the model switched),
      else ``refusal``/``pause`` -> :data:`LIFECYCLE_REFUSAL_PAUSE`, else
      ``permission`` -> :data:`LIFECYCLE_PERMISSION_BLOCK`. Any serving model
      named via the audit's fallback keys is carried along. Events keep their
      transcript order and a 1-based per-kind ordinal (append-only streams
      make the ordinal a stable identity);
    - ``result`` entries are counted; safe metadata (subtype, boolean
      ``is_error``, stop reason) is kept only when exactly one result exists
      — with several, none is silently chosen;
    - malformed evidence uses the audit's reason codes restricted to
      :data:`LIFECYCLE_INTEGRITY_REASONS`. A parse failure on the file's
      unterminated last line is NOT malformed evidence: it is an in-progress
      write, reported separately as ``incomplete_trailing`` and tolerated
      until the line completes;
    - session ids are collected exactly as in the audit (snake_case first,
      camelCase accepted, conflicting values flagged).

    Nothing from the transcript other than these bounded structural fields
    (subtypes, model names, reason codes, session ids) is ever returned —
    no prompts, message text, tool payloads, or result free text.
    Raises ``OSError`` only if the file cannot be opened.
    """
    events: list[dict] = []
    ordinals: dict[str, int] = {}
    reasons: set[str] = set()
    incomplete_trailing = False
    session_ids: set[str] = set()
    result_count = 0
    result_meta: dict | None = None
    usage_meta: dict | None = None

    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except (ValueError, RecursionError):
                # Same rule as the audit: only the file's last line can lack
                # a newline, and a parse failure there is a truncated,
                # still-in-progress write — tolerated, not malformed.
                if raw_line.endswith("\n"):
                    reasons.add(REASON_MALFORMED_LINE)
                else:
                    incomplete_trailing = True
                continue
            if not isinstance(entry, dict):
                reasons.add(REASON_NON_OBJECT_LINE)
                continue

            snake_id = _nonempty_str(entry.get("session_id"))
            camel_id = _nonempty_str(entry.get("sessionId"))
            if snake_id and camel_id and snake_id != camel_id:
                reasons.add(REASON_CONFLICTING_SESSION_IDS)
            elif snake_id or camel_id:
                session_ids.add(snake_id or camel_id)

            entry_type = entry.get("type")
            if entry_type == "system":
                subtype = _nonempty_str(entry.get("subtype")) or ""
                if "fallback" in subtype:
                    kind = LIFECYCLE_FALLBACK
                elif "refusal" in subtype or "pause" in subtype:
                    kind = LIFECYCLE_REFUSAL_PAUSE
                elif "permission" in subtype:
                    kind = LIFECYCLE_PERMISSION_BLOCK
                else:
                    continue
                model = None
                for key in _FALLBACK_MODEL_KEYS:
                    value = _nonempty_str(entry.get(key))
                    if value and value != SYNTHETIC_MODEL:
                        model = value
                        break
                ordinals[kind] = ordinals.get(kind, 0) + 1
                events.append(
                    {
                        "kind": kind,
                        "ordinal": ordinals[kind],
                        "subtype": subtype,
                        "model": model,
                    }
                )
            elif entry_type == "result":
                result_count += 1
                meta = {
                    "subtype": _nonempty_str(entry.get("subtype")),
                    "is_error": entry.get("is_error")
                    if isinstance(entry.get("is_error"), bool)
                    else None,
                    "stop_reason": _nonempty_str(entry.get("stop_reason")),
                }
                # With several results none is silently chosen.
                result_meta = meta if result_count == 1 else None
                # Bounded usage aggregate for the watchdog's terminal
                # events: only when structurally available — a missing or
                # malformed modelUsage yields None (usage corruption is not
                # lifecycle-relevant and never taints completion evidence).
                current_usage = None
                if "modelUsage" in entry:
                    current_usage, malformed = _aggregate_model_usage(
                        entry.get("modelUsage")
                    )
                    if malformed:
                        current_usage = None
                usage_meta = current_usage if result_count == 1 else None

    return {
        "schema_version": SCHEMA_VERSION,
        "events": events,
        "result_count": result_count,
        "result": result_meta,
        "usage": usage_meta,
        "integrity_reasons": sorted(reasons),
        "incomplete_trailing": incomplete_trailing,
        "session_ids": sorted(session_ids),
    }


def audit_transcript(path: Path | str, requested_model: str) -> dict:
    """Audit one Claude Code JSONL transcript for model purity.

    Returns the stable audit object (see module docstring); the caller is
    responsible for validating ``path``. Raises ``OSError`` only if the file
    cannot be opened; content problems become reason codes, never exceptions.
    """
    models_by_id: dict[str, str] = {}  # unique message id -> non-synthetic model
    synthetic_ids: set[str] = set()
    synthetic_without_id = 0
    reasons: set[str] = set()
    fallback_count = 0
    fallback_models: set[str] = set()
    model_usage_keys: set[str] = set()
    session_ids: set[str] = set()
    result_meta: dict | None = None
    result_count = 0
    usage_meta: dict | None = None
    usage_malformed = False
    # Id of the last unique assistant message with non-empty text; a special
    # False sentinel means the last text message can never be attributed.
    final_text_id: str | None | bool = None

    # errors="replace" keeps undecodable bytes from raising: they surface as
    # malformed-line evidence instead of a traceback.
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except (ValueError, RecursionError):
                # RecursionError: valid JSON nested past the recursion limit
                # is the same evidence problem as a malformed line, and the
                # stack has unwound so continuing the scan is safe.
                # Only the file's last line can lack a newline: a parse
                # failure there is a truncated/in-progress write.
                if raw_line.endswith("\n"):
                    reasons.add(REASON_MALFORMED_LINE)
                else:
                    reasons.add(REASON_INCOMPLETE_TRAILING)
                continue
            if not isinstance(entry, dict):
                reasons.add(REASON_NON_OBJECT_LINE)
                continue

            # Real stream-json events use snake_case `session_id`; older
            # camelCase `sessionId` is still accepted. Both present and
            # unequal means the entry's identity is ambiguous: flag it and
            # record neither rather than silently pick one.
            snake_id = _nonempty_str(entry.get("session_id"))
            camel_id = _nonempty_str(entry.get("sessionId"))
            if snake_id and camel_id and snake_id != camel_id:
                reasons.add(REASON_CONFLICTING_SESSION_IDS)
            elif snake_id or camel_id:
                session_ids.add(snake_id or camel_id)

            entry_type = entry.get("type")
            if entry_type == "assistant":
                message = entry.get("message")
                if not isinstance(message, dict):
                    continue
                model = _nonempty_str(message.get("model"))
                message_id = _nonempty_str(message.get("id"))
                if model == SYNTHETIC_MODEL:
                    if message_id:
                        synthetic_ids.add(message_id)
                    else:
                        synthetic_without_id += 1
                elif model:
                    if message_id is None:
                        reasons.add(REASON_MISSING_MESSAGE_ID)
                    else:
                        previous = models_by_id.get(message_id)
                        if previous is not None and previous != model:
                            reasons.add(REASON_CONFLICTING_DUPLICATE_ID)
                        else:
                            models_by_id[message_id] = model
                if _has_text_content(message):
                    # Attribution happens after the scan via models_by_id, so
                    # a text-bearing chunk still resolves to its message's
                    # model even if another chunk carried it.
                    final_text_id = message_id if message_id else False
            elif entry_type == "system":
                subtype = _nonempty_str(entry.get("subtype")) or ""
                if "fallback" in subtype or "refusal" in subtype:
                    fallback_count += 1
                    for key in _FALLBACK_MODEL_KEYS:
                        value = _nonempty_str(entry.get(key))
                        if value and value != SYNTHETIC_MODEL:
                            fallback_models.add(value)
            elif entry_type == "result":
                result_count += 1
                usage = entry.get("modelUsage")
                if isinstance(usage, dict):
                    model_usage_keys.update(k for k in usage if _nonempty_str(k))
                # Bounded usage aggregate: explicit None when absent, an
                # integrity failure (sticky) when structurally corrupt, and
                # never chosen from one of several results.
                current_usage = None
                if "modelUsage" in entry:
                    current_usage, malformed = _aggregate_model_usage(usage)
                    if malformed:
                        usage_malformed = True
                usage_meta = current_usage if result_count == 1 else None
                # Safe fields only; the free-text `result` is never copied.
                result_meta = {
                    "subtype": _nonempty_str(entry.get("subtype")),
                    "is_error": entry.get("is_error")
                    if isinstance(entry.get("is_error"), bool)
                    else None,
                    "stop_reason": _nonempty_str(entry.get("stop_reason")),
                }

    observed: dict[str, int] = {}
    for model in models_by_id.values():
        observed[model] = observed.get(model, 0) + 1
    observed = {model: observed[model] for model in sorted(observed)}

    final_response_model = (
        models_by_id.get(final_text_id) if isinstance(final_text_id, str) else None
    )
    synthetic_count = len(synthetic_ids) + synthetic_without_id

    # One completed transcript must carry exactly one successful top-level
    # result event. Anything else — interrupted stream, concatenated runs,
    # errored run, ambiguous is_error — is incomplete integrity evidence.
    if usage_malformed:
        # Corrupt optional usage must never falsely prove model purity.
        reasons.add(REASON_MALFORMED_MODEL_USAGE)
        usage_meta = None
    if result_count == 0:
        reasons.add(REASON_MISSING_TERMINAL_RESULT)
    elif result_count > 1:
        reasons.add(REASON_MULTIPLE_TERMINAL_RESULTS)
        result_meta = None  # never silently choose one of several results
    elif not (
        result_meta is not None
        and result_meta["subtype"] == "success"
        and result_meta["is_error"] is False
    ):
        reasons.add(REASON_UNSUCCESSFUL_TERMINAL_RESULT)

    evidence_complete = not (reasons & INTEGRITY_REASONS)

    if not evidence_complete:
        verdict = VERDICT_UNKNOWN
    elif any(model != requested_model for model in observed):
        verdict = VERDICT_MIXED
    elif any(model != requested_model for model in fallback_models):
        verdict = VERDICT_MIXED
    elif fallback_count:
        # Confirmed fallback/refusal without proof of a different serving
        # model: purity is invalidated but MIXED cannot be proven.
        verdict = VERDICT_UNKNOWN
        reasons.add(REASON_FALLBACK_UNCLASSIFIED)
    elif not observed:
        verdict = VERDICT_UNKNOWN
        reasons.add(
            REASON_SYNTHETIC_ONLY if synthetic_count else REASON_NO_OBSERVED_MODELS
        )
    elif final_response_model != requested_model:
        # All observed models equal R here, so the only failure mode is an
        # unprovable final response.
        verdict = VERDICT_UNKNOWN
        reasons.add(REASON_NO_FINAL_RESPONSE)
    else:
        verdict = VERDICT_PURE

    return {
        "schema_version": SCHEMA_VERSION,
        "verdict": verdict,
        "requested_model": requested_model,
        "observed_message_models": observed,
        "synthetic_message_count": synthetic_count,
        "final_response_model": final_response_model,
        "auxiliary_models": sorted(model_usage_keys - set(observed)),
        "fallback_event_count": fallback_count,
        "fallback_models": sorted(fallback_models),
        "evidence_complete": evidence_complete,
        "reason_codes": sorted(reasons),
        "result": result_meta,
        "usage": usage_meta,
        "session_ids": sorted(session_ids),
    }
