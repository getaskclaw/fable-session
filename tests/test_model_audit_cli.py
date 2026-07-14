"""CLI contract for `fable-session audit` (`model_audit.main`).

Covers the two mutually exclusive input modes, path/manifest validation,
text/json output hygiene, and PURE/MIXED/UNKNOWN exit codes.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import model_audit

FABLE = "claude-fable-5"
OPUS = "claude-opus-4-8"
HAIKU = "claude-haiku-4-5-20251001"
SID = "22222222-2222-4222-8222-222222222222"
SENTINEL = "DO-NOT-PRINT"


def assistant_line(mid, model, text="ok"):
    return json.dumps(
        {
            "type": "assistant",
            "sessionId": SID,
            "message": {
                "id": mid,
                "model": model,
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
            },
        }
    )


def result_line(model_usage=None, subtype="success", is_error=False):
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


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = model_audit.main(argv)
    return rc, out.getvalue(), err.getvalue()


class CliFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.pure = self.write(
            "pure.jsonl",
            [
                assistant_line("msg_01", FABLE, text=f"answer {SENTINEL}"),
                result_line(model_usage={FABLE: {}, HAIKU: {}}),
            ],
        )
        self.mixed = self.write(
            "mixed.jsonl",
            [
                assistant_line("msg_01", FABLE),
                assistant_line("msg_02", OPUS, text="final"),
                result_line(),
            ],
        )
        self.unknown = self.write(
            "unknown.jsonl", [assistant_line("msg_01", FABLE), "{malformed"]
        )
        self.manifest = self.base / "manifest.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "model": FABLE,
                    "expected_transcript_path": str(self.pure),
                    "status": "launched",
                    "run_id": "20260710T000000Z-example-abc123",
                }
            ),
            encoding="utf-8",
        )

    def write(self, name, lines):
        path = self.base / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


class TestVerdictExitCodes(CliFixture):
    def test_pure_exits_0_with_stable_json(self):
        rc, out, err = run_cli(
            ["--transcript", str(self.pure), "--requested-model", FABLE,
             "--format", "json"]
        )
        self.assertEqual(rc, 0, err)
        audit = json.loads(out)
        self.assertEqual(audit["schema_version"], 1)
        self.assertEqual(audit["verdict"], "PURE")
        self.assertEqual(audit["requested_model"], FABLE)
        self.assertEqual(audit["observed_message_models"], {FABLE: 1})
        self.assertEqual(audit["auxiliary_models"], [HAIKU])
        # JSON carries no transcript content and no paths.
        self.assertNotIn(SENTINEL, out)
        self.assertNotIn(str(self.pure), out)

    def test_mixed_exits_1(self):
        rc, out, _ = run_cli(
            ["--transcript", str(self.mixed), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 1)
        self.assertIn("verdict: MIXED", out)

    def test_unknown_exits_2(self):
        rc, out, _ = run_cli(
            ["--transcript", str(self.unknown), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("verdict: UNKNOWN", out)

    def test_deeply_nested_transcript_line_exits_2_without_traceback(self):
        # A JSON line nested past the recursion limit is an evidence-integrity
        # failure: UNKNOWN/exit 2, never a traceback or exit 1 (MIXED's code).
        deep = self.write("deep.jsonl", ["[" * 100_000 + "]" * 100_000])
        rc, out, err = run_cli(
            ["--transcript", str(deep), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("verdict: UNKNOWN", out)
        self.assertIn("malformed_json_line", out)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn("[[[", out + err)

    def test_interrupted_stream_without_result_exits_2(self):
        # Real interrupted-stream shape: only requested-model assistant text,
        # trailing status event, no top-level result. Never PURE.
        interrupted = self.write(
            "interrupted.jsonl",
            [
                assistant_line("msg_01", FABLE, text="looks final"),
                json.dumps(
                    {"type": "system", "subtype": "status", "status": "requesting"}
                ),
            ],
        )
        rc, out, err = run_cli(
            ["--transcript", str(interrupted), "--requested-model", FABLE,
             "--format", "json"]
        )
        self.assertEqual(rc, 2, err)
        audit = json.loads(out)
        self.assertEqual(audit["verdict"], "UNKNOWN")
        self.assertFalse(audit["evidence_complete"])
        self.assertIn("missing_terminal_result", audit["reason_codes"])
        self.assertIsNone(audit["result"])

    def test_unsuccessful_result_exits_2(self):
        errored = self.write(
            "errored.jsonl",
            [
                assistant_line("msg_01", FABLE),
                result_line(subtype="error_during_execution", is_error=True),
            ],
        )
        rc, out, _ = run_cli(
            ["--transcript", str(errored), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("verdict: UNKNOWN", out)
        self.assertIn("unsuccessful_terminal_result", out)

    def test_multiple_results_exit_2(self):
        concatenated = self.write(
            "concatenated.jsonl",
            [
                assistant_line("msg_01", FABLE),
                result_line(),
                assistant_line("msg_02", FABLE, text="second run"),
                result_line(),
            ],
        )
        rc, out, _ = run_cli(
            ["--transcript", str(concatenated), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("verdict: UNKNOWN", out)
        self.assertIn("multiple_terminal_results", out)

    def test_text_output_default_and_content_free(self):
        rc, out, _ = run_cli(
            ["--transcript", str(self.pure), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 0)
        self.assertIn("verdict: PURE", out)
        self.assertIn(f"requested model: {FABLE}", out)
        self.assertNotIn(SENTINEL, out)


class TestUsageReporting(CliFixture):
    """0.3.0b1: privacy-safe usage aggregates ride the audit output —
    stable bounded keys in JSON, an explicit null/unavailable for missing
    or malformed optional usage, never any transcript text."""

    USAGE = {
        FABLE: {"inputTokens": 10, "outputTokens": 20,
                "cacheReadInputTokens": 30, "cacheCreationInputTokens": 40,
                "webSearchRequests": 1, "costUSD": 0.75},
        HAIKU: {"inputTokens": 1, "outputTokens": 2,
                "cacheReadInputTokens": 3, "cacheCreationInputTokens": 4,
                "webSearchRequests": 0, "costUSD": 0.25},
    }

    def test_json_output_carries_bounded_usage(self):
        path = self.write("usage.jsonl", [
            assistant_line("msg_01", FABLE, text="done"),
            result_line(model_usage=self.USAGE),
        ])
        rc, out, err = run_cli(["--transcript", str(path),
                                "--requested-model", FABLE,
                                "--format", "json"])
        self.assertEqual(rc, 0, err)
        audit = json.loads(out)
        self.assertEqual(audit["usage"], {
            "input_tokens": 11,
            "output_tokens": 22,
            "cache_read_input_tokens": 33,
            "cache_creation_input_tokens": 44,
            "web_search_requests": 1,
            "total_cost_usd": 1.0,
        })

    def test_json_missing_usage_is_an_explicit_null(self):
        path = self.write("no-usage.jsonl", [
            assistant_line("msg_01", FABLE, text="done"),
            result_line(),
        ])
        rc, out, _ = run_cli(["--transcript", str(path),
                              "--requested-model", FABLE,
                              "--format", "json"])
        self.assertEqual(rc, 0)
        audit = json.loads(out)
        self.assertIn("usage", audit)
        self.assertIsNone(audit["usage"])

    def test_json_malformed_usage_is_null_and_never_pure(self):
        path = self.write("bad-usage.jsonl", [
            assistant_line("msg_01", FABLE, text="done"),
            result_line(model_usage={FABLE: {"inputTokens": "corrupt"}}),
        ])
        rc, out, _ = run_cli(["--transcript", str(path),
                              "--requested-model", FABLE,
                              "--format", "json"])
        self.assertEqual(rc, 2, "usage corruption must not prove purity")
        audit = json.loads(out)
        self.assertIsNone(audit["usage"])
        self.assertIn("malformed_model_usage", audit["reason_codes"])
        self.assertEqual(audit["verdict"], "UNKNOWN")

    def test_text_output_reports_usage_without_content(self):
        path = self.write("usage-text.jsonl", [
            assistant_line("msg_01", FABLE, text=f"done {SENTINEL}"),
            result_line(model_usage=self.USAGE),
        ])
        rc, out, _ = run_cli(["--transcript", str(path),
                              "--requested-model", FABLE])
        self.assertEqual(rc, 0)
        self.assertIn("usage:", out)
        self.assertIn("input_tokens=11", out)
        self.assertIn("total_cost_usd=1.0", out)
        self.assertNotIn(SENTINEL, out)

    def test_text_output_says_usage_unavailable(self):
        path = self.write("usage-none.jsonl", [
            assistant_line("msg_01", FABLE, text="done"),
            result_line(),
        ])
        rc, out, _ = run_cli(["--transcript", str(path),
                              "--requested-model", FABLE])
        self.assertEqual(rc, 0)
        self.assertIn("usage: unavailable", out)


class TestManifestMode(CliFixture):
    def test_manifest_mode_matches_explicit_mode(self):
        rc_a, out_a, _ = run_cli(
            ["--transcript", str(self.pure), "--requested-model", FABLE,
             "--format", "json"]
        )
        rc_b, out_b, _ = run_cli(
            ["--manifest", str(self.manifest), "--format", "json"]
        )
        self.assertEqual((rc_a, json.loads(out_a)), (rc_b, json.loads(out_b)))

    def test_manifest_is_not_mutated(self):
        before = self.manifest.read_bytes()
        run_cli(["--manifest", str(self.manifest)])
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_malformed_manifest_fails_handled(self):
        bad = self.base / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        rc, _, err = run_cli(["--manifest", str(bad)])
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_deeply_nested_manifest_exits_2_without_traceback(self):
        deep = self.base / "deep.json"
        deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
        rc, out, err = run_cli(["--manifest", str(deep)])
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn("[[[", out + err)

    def test_manifest_missing_or_empty_fields_fail(self):
        for payload in (
            {"expected_transcript_path": str(self.pure)},          # no model
            {"model": FABLE},                                      # no transcript
            {"model": "", "expected_transcript_path": str(self.pure)},
            {"model": FABLE, "expected_transcript_path": ""},
            {"model": 7, "expected_transcript_path": str(self.pure)},
            ["not", "an", "object"],
        ):
            manifest = self.base / "field.json"
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            rc, _, err = run_cli(["--manifest", str(manifest)])
            self.assertEqual(rc, 2, payload)
            self.assertTrue(err.strip(), payload)


class TestInputValidation(CliFixture):
    def test_input_modes_are_mutually_exclusive(self):
        rc, _, err = run_cli(
            ["--transcript", str(self.pure), "--requested-model", FABLE,
             "--manifest", str(self.manifest)]
        )
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_missing_input_mode_fails(self):
        rc, _, err = run_cli([])
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_transcript_without_requested_model_fails(self):
        rc, _, err = run_cli(["--transcript", str(self.pure)])
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_relative_path_fails(self):
        rc, _, err = run_cli(
            ["--transcript", "pure.jsonl", "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("absolute", err)

    def test_missing_file_fails(self):
        rc, _, err = run_cli(
            ["--transcript", str(self.base / "nope.jsonl"),
             "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_symlinked_transcript_rejected(self):
        link = self.base / "link.jsonl"
        os.symlink(self.pure, link)
        rc, _, err = run_cli(
            ["--transcript", str(link), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertIn("symlink", err)

    def test_symlinked_manifest_rejected(self):
        link = self.base / "manifest-link.json"
        os.symlink(self.manifest, link)
        rc, _, err = run_cli(["--manifest", str(link)])
        self.assertEqual(rc, 2)
        self.assertIn("symlink", err)

    def test_directory_as_transcript_rejected(self):
        rc, _, err = run_cli(
            ["--transcript", str(self.base), "--requested-model", FABLE]
        )
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())


class TestPackaging(unittest.TestCase):
    def test_console_scripts_registered(self):
        pyproject = (
            Path(__file__).resolve().parents[1] / "pyproject.toml"
        ).read_text(encoding="utf-8")
        # Exactly the canonical command; the deprecated 0.1 aliases were
        # removed in 0.3.0b1 after their one migration release.
        self.assertIn('fable-session = "fable_session.cli:main"', pyproject)
        self.assertNotIn("claude-context-audit-models", pyproject)
        self.assertNotIn("legacy_main", pyproject)


if __name__ == "__main__":
    unittest.main()
