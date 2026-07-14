"""Model-purity audit parser contract (`jsonl.audit_transcript`, Task 6 slice).

Fixtures are small sanitized JSONL transcripts with fake session ids. Every
free-text payload carries a DO-NOT-PRINT sentinel so tests can prove the
audit output never copies transcript content.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import jsonl

FABLE = "claude-fable-5"
OPUS = "claude-opus-4-8"
HAIKU = "claude-haiku-4-5-20251001"
SID = "11111111-1111-4111-8111-111111111111"
SENTINEL = "DO-NOT-PRINT"


def assistant_line(mid, model, text="ok", session=SID):
    message = {
        "model": model,
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": "end_turn",
    }
    if mid is not None:
        message["id"] = mid
    return json.dumps({"type": "assistant", "sessionId": session, "message": message})


def tool_use_line(mid, model, session=SID):
    """Assistant message with no text content (tool call only)."""
    message = {
        "id": mid,
        "model": model,
        "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": f"cmd {SENTINEL}"}}
        ],
    }
    return json.dumps({"type": "assistant", "sessionId": session, "message": message})


def user_line(session=SID):
    return json.dumps(
        {
            "type": "user",
            "sessionId": session,
            "message": {"role": "user", "content": f"prompt {SENTINEL}"},
        }
    )


def result_line(subtype="success", is_error=False, model_usage=None):
    obj = {
        "type": "result",
        "subtype": subtype,
        "is_error": is_error,
        "result": f"result free text {SENTINEL}",
        "stop_reason": "end_turn",
        "sessionId": SID,
    }
    if model_usage is not None:
        obj["modelUsage"] = model_usage
    return json.dumps(obj)


def fallback_line(model=None):
    obj = {"type": "system", "subtype": "model_refusal_fallback", "sessionId": SID}
    if model is not None:
        obj["model"] = model
    return json.dumps(obj)


class AuditFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def write_transcript(self, lines, trailing_newline=True):
        path = self.base / "session.jsonl"
        path.write_text(
            "\n".join(lines) + ("\n" if trailing_newline else ""), encoding="utf-8"
        )
        return path

    def audit(self, lines, requested=FABLE, trailing_newline=True):
        return jsonl.audit_transcript(
            self.write_transcript(lines, trailing_newline), requested
        )


GOOD_USAGE = {
    FABLE: {
        "inputTokens": 100,
        "outputTokens": 350,
        "cacheReadInputTokens": 50000,
        "cacheCreationInputTokens": 12000,
        "webSearchRequests": 2,
        "costUSD": 1.25,
        "contextWindow": 200000,
    },
    HAIKU: {
        "inputTokens": 89,
        "outputTokens": 43,
        "cacheReadInputTokens": 3163,
        "cacheCreationInputTokens": 1698,
        "webSearchRequests": 0,
        "costUSD": 0.5,
        "contextWindow": 200000,
    },
}


class TestUsageExtraction(AuditFixture):
    """0.3.0b1 privacy-safe run usage: bounded aggregates from the single
    terminal result's modelUsage — never prompt/result/tool text. Missing
    optional usage is an explicit null; malformed usage is an explicit null
    plus an integrity reason (it must never falsely prove purity)."""

    def pure_lines(self, model_usage):
        return [
            assistant_line("msg_01", FABLE, text=f"done {SENTINEL}"),
            result_line(model_usage=model_usage),
        ]

    def test_helper_model_usage_aggregates_across_models(self):
        audit = self.audit(self.pure_lines(GOOD_USAGE))
        self.assertEqual(audit["verdict"], jsonl.VERDICT_PURE)
        self.assertEqual(
            audit["usage"],
            {
                "input_tokens": 189,
                "output_tokens": 393,
                "cache_read_input_tokens": 53163,
                "cache_creation_input_tokens": 13698,
                "web_search_requests": 2,
                "total_cost_usd": 1.75,
            },
        )

    def test_usage_is_json_safe_and_carries_no_transcript_text(self):
        audit = self.audit(self.pure_lines(GOOD_USAGE))
        self.assertNotIn(SENTINEL, json.dumps(audit))

    def test_missing_model_usage_is_an_explicit_null_not_zeroes(self):
        audit = self.audit(self.pure_lines(None))
        self.assertIsNone(audit["usage"])
        self.assertEqual(audit["verdict"], jsonl.VERDICT_PURE)
        self.assertNotIn("malformed_model_usage", audit["reason_codes"])

    def test_repeated_message_chunks_do_not_disturb_usage(self):
        lines = [
            assistant_line("msg_01", FABLE, text=""),
            assistant_line("msg_01", FABLE, text="done"),
            result_line(model_usage=GOOD_USAGE),
        ]
        audit = self.audit(lines)
        self.assertEqual(audit["verdict"], jsonl.VERDICT_PURE)
        self.assertEqual(audit["usage"]["input_tokens"], 189)

    def test_multiple_terminal_results_never_choose_a_usage(self):
        lines = self.pure_lines(GOOD_USAGE) + [result_line(model_usage=GOOD_USAGE)]
        audit = self.audit(lines)
        self.assertIsNone(audit["usage"])
        self.assertEqual(audit["verdict"], jsonl.VERDICT_UNKNOWN)
        self.assertIn(jsonl.REASON_MULTIPLE_TERMINAL_RESULTS,
                      audit["reason_codes"])

    def assert_malformed(self, model_usage):
        audit = self.audit(self.pure_lines(model_usage))
        self.assertIsNone(audit["usage"], model_usage)
        self.assertIn("malformed_model_usage", audit["reason_codes"])
        self.assertEqual(
            audit["verdict"], jsonl.VERDICT_UNKNOWN,
            "corrupt optional usage must never falsely prove model purity",
        )
        self.assertFalse(audit["evidence_complete"])

    def test_non_dict_model_usage_is_malformed(self):
        self.assert_malformed(["not", "a", "dict"])

    def test_non_dict_model_entry_is_malformed(self):
        self.assert_malformed({FABLE: 12})

    def test_string_numeric_field_is_malformed(self):
        self.assert_malformed({FABLE: {"inputTokens": "100"}})

    def test_boolean_numeric_field_is_malformed(self):
        self.assert_malformed({FABLE: {"outputTokens": True}})

    def test_negative_token_count_is_malformed(self):
        self.assert_malformed({FABLE: {"cacheReadInputTokens": -1}})

    def test_float_token_count_is_malformed(self):
        self.assert_malformed({FABLE: {"inputTokens": 10.5}})

    def test_negative_cost_is_malformed(self):
        self.assert_malformed({FABLE: {"costUSD": -0.5}})

    def test_non_finite_cost_is_malformed(self):
        # Python's json module parses bare NaN/Infinity literals, so a
        # transcript can genuinely carry them.
        for literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                lines = [
                    assistant_line("msg_01", FABLE),
                    result_line().replace(
                        '"stop_reason"',
                        f'"modelUsage": {{"{FABLE}": {{"costUSD": {literal}}}}}, '
                        '"stop_reason"',
                    ),
                ]
                audit = self.audit(lines)
                self.assertIsNone(audit["usage"])
                self.assertIn("malformed_model_usage", audit["reason_codes"])
                self.assertEqual(audit["verdict"], jsonl.VERDICT_UNKNOWN)

    def test_empty_model_usage_is_a_truthful_zero_aggregate(self):
        audit = self.audit(self.pure_lines({}))
        self.assertEqual(audit["verdict"], jsonl.VERDICT_PURE)
        self.assertEqual(audit["usage"]["input_tokens"], 0)
        self.assertEqual(audit["usage"]["total_cost_usd"], 0)

    def test_missing_fields_within_an_entry_are_tolerated(self):
        audit = self.audit(self.pure_lines({FABLE: {"inputTokens": 7}}))
        self.assertEqual(audit["verdict"], jsonl.VERDICT_PURE)
        self.assertEqual(audit["usage"]["input_tokens"], 7)
        self.assertEqual(audit["usage"]["output_tokens"], 0)


class TestPureAndCounting(AuditFixture):
    def test_pure_with_duplicate_chunks_counts_message_ids_once(self):
        # msg_01 streamed as two chunks (first without text) must count once;
        # blank lines and non-assistant lines are tolerated/ignored.
        audit = self.audit(
            [
                user_line(),
                assistant_line("msg_01", FABLE, text=""),
                assistant_line("msg_01", FABLE, text="chunked answer"),
                "",
                assistant_line("msg_02", FABLE, text="final answer"),
                result_line(model_usage={FABLE: {"inputTokens": 1}}),
            ]
        )
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["observed_message_models"], {FABLE: 2})
        self.assertEqual(audit["final_response_model"], FABLE)
        self.assertEqual(audit["synthetic_message_count"], 0)
        self.assertEqual(audit["fallback_event_count"], 0)
        self.assertTrue(audit["evidence_complete"])
        self.assertEqual(audit["reason_codes"], [])
        self.assertEqual(audit["session_ids"], [SID])
        self.assertEqual(audit["schema_version"], 1)

    def test_result_metadata_is_safe_fields_only(self):
        audit = self.audit(
            [assistant_line("msg_01", FABLE), result_line(subtype="success")]
        )
        self.assertEqual(
            audit["result"],
            {"subtype": "success", "is_error": False, "stop_reason": "end_turn"},
        )
        # No transcript content anywhere in the audit object.
        self.assertNotIn(SENTINEL, json.dumps(audit))

    def test_helper_model_in_model_usage_only_stays_pure(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                result_line(model_usage={FABLE: {}, HAIKU: {}}),
            ]
        )
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["observed_message_models"], {FABLE: 1})
        # Auxiliary/helper models are reported separately from message models.
        self.assertEqual(audit["auxiliary_models"], [HAIKU])


class TestMixed(AuditFixture):
    def test_fable_plus_opus_message_ids_are_mixed(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                assistant_line("msg_02", OPUS),
                assistant_line("msg_03", FABLE, text="back on fable"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "MIXED")
        self.assertEqual(audit["observed_message_models"], {FABLE: 2, OPUS: 1})
        self.assertTrue(audit["evidence_complete"])

    def test_final_response_on_other_model_is_mixed(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                assistant_line("msg_02", OPUS, text="the final word"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "MIXED")
        self.assertEqual(audit["final_response_model"], OPUS)

    def test_fallback_event_naming_other_serving_model_is_mixed(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                fallback_line(model=OPUS),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "MIXED")
        self.assertEqual(audit["fallback_event_count"], 1)
        self.assertIn(OPUS, audit["fallback_models"])


class TestSessionIdCapture(AuditFixture):
    """Real ``stream-json`` events carry top-level snake_case ``session_id``."""

    SID2 = "22222222-2222-4222-8222-222222222222"

    @staticmethod
    def with_session_fields(line, **fields):
        """Replace a fixture line's session fields with exactly `fields`."""
        obj = json.loads(line)
        obj.pop("sessionId", None)
        obj.update(fields)
        return json.dumps(obj)

    def test_snake_case_session_id_is_captured(self):
        # Real Claude stream events use `session_id`, never `sessionId`.
        lines = [
            self.with_session_fields(line, session_id=SID)
            for line in [
                assistant_line("msg_01", FABLE, text="answer"),
                result_line(),
            ]
        ]
        audit = self.audit(lines)
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["session_ids"], [SID])

    def test_equal_snake_and_camel_fields_record_once(self):
        lines = [
            self.with_session_fields(
                assistant_line("msg_01", FABLE, text="answer"),
                session_id=SID,
                sessionId=SID,
            ),
            result_line(),
        ]
        audit = self.audit(lines)
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["session_ids"], [SID])

    def test_conflicting_session_id_fields_is_unknown(self):
        # Both fields present with different non-empty values: ambiguous
        # evidence identity — never silently pick one.
        lines = [
            self.with_session_fields(
                assistant_line("msg_01", FABLE, text="answer"),
                session_id=SID,
                sessionId=self.SID2,
            ),
            result_line(),
        ]
        audit = self.audit(lines)
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("conflicting_session_id_fields", audit["reason_codes"])
        # Neither conflicting value is chosen.
        self.assertEqual(audit["session_ids"], [SID])

    def test_empty_or_non_string_session_fields_are_ignored_and_stay_pure(self):
        # Missing/empty session ids are provenance gaps, not purity failures.
        lines = [
            self.with_session_fields(
                assistant_line("msg_01", FABLE, text="answer"), session_id=""
            ),
            self.with_session_fields(result_line(), session_id=7, sessionId=None),
        ]
        audit = self.audit(lines)
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["session_ids"], [])


class TestUnknown(AuditFixture):
    def test_synthetic_only_is_unknown(self):
        audit = self.audit(
            [
                assistant_line("msg_01", "<synthetic>", text="synthetic notice"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertEqual(audit["observed_message_models"], {})
        self.assertEqual(audit["synthetic_message_count"], 1)
        self.assertIsNone(audit["final_response_model"])
        self.assertIn("synthetic_only_evidence", audit["reason_codes"])

    def test_fallback_without_serving_model_is_unknown(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                fallback_line(model=None),
                assistant_line("msg_02", FABLE, text="continued"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertEqual(audit["fallback_event_count"], 1)
        self.assertIn("fallback_without_serving_model", audit["reason_codes"])

    def test_malformed_middle_line_is_unknown_but_counts_continue(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                '{"type": "assistant", not json',
                assistant_line("msg_02", FABLE),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("malformed_json_line", audit["reason_codes"])
        # Scanning continued: later valid lines still counted for diagnostics.
        self.assertEqual(audit["observed_message_models"], {FABLE: 2})

    def test_deeply_nested_json_line_is_unknown_not_recursion_error(self):
        # Valid JSON nested past CPython's recursion limit must become
        # malformed-line evidence, never an escaping RecursionError.
        deep = "[" * 100_000 + "]" * 100_000
        audit = self.audit(
            [assistant_line("msg_01", FABLE), deep, result_line()]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("malformed_json_line", audit["reason_codes"])
        # Scanning continued past the pathological line.
        self.assertEqual(audit["observed_message_models"], {FABLE: 1})

    def test_deeply_nested_incomplete_trailing_line_is_unknown(self):
        audit = self.audit(
            [assistant_line("msg_01", FABLE), "[" * 100_000],
            trailing_newline=False,
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("incomplete_trailing_json", audit["reason_codes"])

    def test_incomplete_trailing_json_is_unknown(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                '{"type": "assistant", "message": {"id": "msg',
            ],
            trailing_newline=False,
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("incomplete_trailing_json", audit["reason_codes"])

    def test_non_object_json_line_is_unknown(self):
        audit = self.audit(
            [assistant_line("msg_01", FABLE), '["not", "an", "object"]', result_line()]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertIn("non_object_line", audit["reason_codes"])

    def test_duplicate_id_with_conflicting_models_is_unknown_not_mixed(self):
        # Integrity failure takes precedence over the tempting MIXED verdict.
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                assistant_line("msg_01", OPUS, text="same id, other model"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("conflicting_duplicate_message_id", audit["reason_codes"])

    def test_model_bearing_message_without_id_is_unknown(self):
        audit = self.audit(
            [assistant_line(None, FABLE), assistant_line("msg_02", FABLE), result_line()]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("missing_message_id", audit["reason_codes"])

    def test_no_final_assistant_text_is_unknown(self):
        audit = self.audit(
            [tool_use_line("msg_01", FABLE), result_line()]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertIsNone(audit["final_response_model"])
        self.assertEqual(audit["observed_message_models"], {FABLE: 1})
        self.assertIn("final_response_model_unproven", audit["reason_codes"])


class TestTerminalResultCompleteness(AuditFixture):
    """PURE/MIXED require exactly one successful top-level result event.

    An interrupted or concatenated stream is not one completed transcript;
    terminal-result completeness is integrity evidence with the same
    highest UNKNOWN precedence as malformed/conflicting lines.
    """

    def test_fable_text_without_result_is_unknown(self):
        # The real interrupted-stream shape: only requested-model assistant
        # messages, trailing status event, no top-level result.
        audit = self.audit(
            [
                user_line(),
                assistant_line("msg_01", FABLE, text="looks like a final answer"),
                json.dumps(
                    {"type": "system", "subtype": "status", "status": "requesting"}
                ),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("missing_terminal_result", audit["reason_codes"])
        self.assertIsNone(audit["result"])

    def test_error_during_execution_result_is_unknown(self):
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                result_line(subtype="error_during_execution", is_error=True),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("unsuccessful_terminal_result", audit["reason_codes"])
        # Safe result metadata is still reported for the single result seen.
        self.assertEqual(audit["result"]["subtype"], "error_during_execution")
        self.assertIs(audit["result"]["is_error"], True)

    def test_success_subtype_with_missing_or_non_boolean_is_error_is_unknown(self):
        base = json.loads(result_line(subtype="success"))
        missing = dict(base)
        del missing["is_error"]
        non_boolean = dict(base, is_error="false")
        for label, obj in (("missing", missing), ("non-boolean", non_boolean)):
            with self.subTest(is_error=label):
                audit = self.audit(
                    [assistant_line("msg_01", FABLE), json.dumps(obj)]
                )
                self.assertEqual(audit["verdict"], "UNKNOWN")
                self.assertFalse(audit["evidence_complete"])
                self.assertIn(
                    "unsuccessful_terminal_result", audit["reason_codes"]
                )

    def test_two_successful_results_is_unknown(self):
        # A concatenated/multi-run file is not one completed transcript;
        # never silently choose one of the results.
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                result_line(),
                assistant_line("msg_02", FABLE, text="second run"),
                result_line(),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("multiple_terminal_results", audit["reason_codes"])
        self.assertIsNone(audit["result"])

    def test_missing_result_outranks_observed_other_model(self):
        # Incomplete terminal-result evidence forces UNKNOWN even though an
        # observed Opus message would otherwise prove MIXED: this is an
        # invalid/incomplete run, not a trustworthy completed audit.
        audit = self.audit(
            [
                assistant_line("msg_01", FABLE),
                assistant_line("msg_02", OPUS, text="other model"),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("missing_terminal_result", audit["reason_codes"])
        self.assertEqual(audit["observed_message_models"], {FABLE: 1, OPUS: 1})

    def test_unsuccessful_result_outranks_observed_other_model(self):
        audit = self.audit(
            [
                assistant_line("msg_01", OPUS, text="other model"),
                result_line(subtype="error_during_execution", is_error=True),
            ]
        )
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertIn("unsuccessful_terminal_result", audit["reason_codes"])


if __name__ == "__main__":
    unittest.main()
