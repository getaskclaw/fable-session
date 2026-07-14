"""Exact-lane watchdog contract (`fable-session watch`, Task 7).

Covers: strict manifest/transcript input validation, silence on no news,
structured-vs-quoted event discrimination, per-event dedupe across scans,
terminal completion / error / ambiguity, --follow auto-exit, exact-lane
interruption without host-wide scanning, partial trailing lines, session
separation, and state-file payload hygiene. No real tmux, sleeping, or
Claude sessions: probes and clocks are injected.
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

from fable_session import watchdog

FABLE = "claude-fable-5"
SONNET = "claude-sonnet-4-5"
SID = "33333333-3333-4333-8333-333333333333"
OTHER_SID = "44444444-4444-4444-8444-444444444444"
SENTINEL = "SECRET-PROMPT-PAYLOAD-DO-NOT-PERSIST"


def assistant_line(text, sid=SID, mid="msg_01"):
    return json.dumps(
        {
            "type": "assistant",
            "session_id": sid,
            "message": {
                "id": mid,
                "model": FABLE,
                "content": [{"type": "text", "text": text}],
            },
        }
    )


def user_line(text, sid=SID):
    return json.dumps(
        {
            "type": "user",
            "session_id": sid,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
    )


def system_line(subtype, sid=SID, **extra):
    return json.dumps({"type": "system", "subtype": subtype, "session_id": sid, **extra})


def result_line(subtype="success", is_error=False, sid=SID):
    return json.dumps(
        {
            "type": "result",
            "subtype": subtype,
            "is_error": is_error,
            "result": f"free text {SENTINEL}",
            "stop_reason": "end_turn",
            "session_id": sid,
        }
    )


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = watchdog.main(argv)
    return rc, out.getvalue(), err.getvalue()


def events_of(out_text):
    return [json.loads(line) for line in out_text.splitlines() if line]


class FakeClock:
    """Deterministic monotonic clock; sleep() advances it."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class WatchdogFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.transcript = self.base / f"{SID}.jsonl"
        self.manifest = self.base / "manifest.json"

    def write_transcript(self, lines, *, trailing_newline=True, path=None):
        path = path or self.transcript
        text = "\n".join(lines)
        if trailing_newline:
            text += "\n"
        path.write_text(text, encoding="utf-8")
        return path

    def write_manifest(self, *, path=None, transcript=None, session_id=SID,
                       tmux_session="ex-lane1", run_id="20260711T000000Z-x-abc",
                       **overrides):
        path = path or self.manifest
        manifest = {
            "session_id": session_id,
            "expected_transcript_path": str(transcript or self.transcript),
            "run_id": run_id,
            "tmux_session": tmux_session,
            "model": FABLE,
            "status": "launched",
        }
        manifest.update(overrides)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def once(self, extra=None):
        return run_cli(["--manifest", str(self.manifest), "--once"] + (extra or []))


class TestInputValidation(WatchdogFixture):
    def test_relative_manifest_fails_closed(self):
        rc, out, err = run_cli(["--manifest", "manifest.json", "--once"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("absolute", err)

    def test_missing_manifest_fails_closed(self):
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")

    def test_symlinked_manifest_fails_closed(self):
        self.write_transcript([assistant_line("hi")])
        real = self.write_manifest(path=self.base / "real-manifest.json")
        link = self.base / "manifest.json"
        os.symlink(real, link)
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("symlink", err)

    def test_directory_manifest_fails_closed(self):
        (self.base / "manifest.json").mkdir()
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")

    def test_malformed_manifest_json_fails_closed(self):
        self.manifest.write_text("{not json", encoding="utf-8")
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("not valid JSON", err)

    def test_manifest_missing_session_id_fails_closed(self):
        self.write_transcript([assistant_line("hi")])
        self.write_manifest(session_id=None)
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertIn("session_id", err)

    def test_manifest_missing_transcript_field_fails_closed(self):
        self.manifest.write_text(json.dumps({"session_id": SID}), encoding="utf-8")
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertIn("expected_transcript_path", err)

    def test_missing_transcript_fails_closed(self):
        self.write_manifest()  # transcript never created
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")

    def test_relative_transcript_fails_closed(self):
        self.write_manifest(transcript="relative/path.jsonl")
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertIn("absolute", err)

    def test_symlinked_transcript_fails_closed(self):
        real = self.write_transcript([assistant_line("hi")],
                                     path=self.base / "real.jsonl")
        link = self.base / f"{SID}.jsonl"
        os.symlink(real, link)
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("symlink", err)

    def test_unsafe_tmux_session_name_fails_closed(self):
        self.write_transcript([assistant_line("hi")])
        self.write_manifest(tmux_session="bad:name.0")
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertIn("tmux_session", err)

    def test_poll_options_rejected_with_once(self):
        self.write_transcript([assistant_line("hi")])
        self.write_manifest()
        rc, out, err = self.once(["--poll-interval", "1"])
        self.assertEqual(rc, 2)
        self.assertIn("--follow", err)

    def test_once_and_follow_mutually_exclusive(self):
        rc, out, err = run_cli(
            ["--manifest", str(self.base / "m.json"), "--once", "--follow"]
        )
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")


class TestSilenceAndQuotedText(WatchdogFixture):
    def test_quiet_once_produces_empty_stdout(self):
        self.write_transcript(
            [system_line("init"), system_line("status"), assistant_line("working")]
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertEqual(err, "")

    def test_quoted_warning_text_is_never_an_event(self):
        self.write_transcript(
            [
                assistant_line('Warning: "Session paused" — model fallback occurred'),
                user_line("permission denied earlier; the refusal was expected"),
            ]
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")

    def test_missing_terminal_result_is_not_called_complete(self):
        self.write_transcript([assistant_line("done, I think")])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")  # no completed event without a result

    def test_partial_trailing_line_is_tolerated_until_complete(self):
        self.write_transcript(
            [assistant_line("working"), '{"type":"result","subtype":"suc'],
            trailing_newline=False,
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")  # neither malformed nor complete
        # Completing the line later makes it exactly one completed event.
        self.write_transcript([assistant_line("working"), result_line()])
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["completed"])


class TestStructuredEvents(WatchdogFixture):
    def test_pause_fallback_and_permission_events_emit_once(self):
        self.write_transcript(
            [
                system_line("session_paused"),
                system_line("model_fallback", model=SONNET),
                system_line("permission_denial"),
                assistant_line("still going"),
            ]
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        events = events_of(out)
        self.assertEqual(
            [e["event"] for e in events],
            ["refusal_pause", "model_fallback", "permission_block"],
        )
        fallback = events[1]
        self.assertEqual(fallback["model"], SONNET)
        self.assertEqual(fallback["subtype"], "model_fallback")
        for event in events:
            self.assertEqual(event["schema_version"], 1)
            self.assertEqual(event["session_id"], SID)

    def test_structured_refusal_emits_refusal_pause(self):
        self.write_transcript([system_line("model_refusal")])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["refusal_pause"])

    def test_repeated_scans_are_silent_after_dedupe(self):
        self.write_transcript(
            [system_line("model_fallback", model=SONNET), assistant_line("hi")]
        )
        self.write_manifest()
        rc1, out1, _ = self.once()
        self.assertEqual(rc1, 0)
        self.assertEqual(len(events_of(out1)), 1)
        rc2, out2, err2 = self.once()
        self.assertEqual(rc2, 0)
        self.assertEqual(out2, "")
        self.assertEqual(err2, "")

    def test_only_new_events_emit_on_later_scan(self):
        self.write_transcript([system_line("model_fallback", model=SONNET)])
        self.write_manifest()
        self.once()
        # Lane appends a structured pause: only the new event is emitted.
        with self.transcript.open("a", encoding="utf-8") as fh:
            fh.write(system_line("session_paused") + "\n")
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["refusal_pause"])

    def test_malformed_evidence_emits_once(self):
        self.write_transcript([assistant_line("ok"), '{"broken', "[1,2]"])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["malformed_evidence"])
        self.assertEqual(
            events[0]["reason_codes"], ["malformed_json_line", "non_object_line"]
        )
        rc2, out2, _ = self.once()
        self.assertEqual(out2, "")


class TestTerminalStates(WatchdogFixture):
    def test_successful_completion_emits_once_and_exits_0(self):
        self.write_transcript([assistant_line("done"), result_line()])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["completed"])
        self.assertEqual(events[0]["subtype"], "success")
        self.assertIs(events[0]["is_error"], False)
        # Second scan: silent, still exit 0.
        rc2, out2, _ = self.once()
        self.assertEqual(rc2, 0)
        self.assertEqual(out2, "")

    def test_unsuccessful_completion_reports_truthfully_and_exits_1(self):
        self.write_transcript(
            [assistant_line("boom"), result_line(subtype="error_during_execution",
                                                 is_error=True)]
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 1)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["completed_error"])
        self.assertEqual(events[0]["subtype"], "error_during_execution")

    def test_multiple_results_are_ambiguous_and_exit_1(self):
        self.write_transcript([result_line(), result_line()])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 1)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["completed_ambiguous"])
        self.assertIn("multiple_terminal_results", events[0]["reason_codes"])

    def test_result_on_malformed_evidence_is_ambiguous(self):
        self.write_transcript(['{"broken', result_line()])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 1)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["completed_ambiguous"])
        self.assertEqual(events[0]["reason_codes"], ["malformed_json_line"])

    def test_ambiguous_boolean_is_error_is_not_success(self):
        self.write_transcript([result_line(is_error="false")])  # string, not bool
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 1)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed_error"])


class TestFollow(WatchdogFixture):
    def follow(self, tmux_alive, clock=None, extra=None):
        clock = clock or FakeClock()
        out = io.StringIO()
        argv = ["--manifest", str(self.manifest), "--follow"] + (extra or [])
        rc = watchdog.run(
            argv, out,
            sleep=clock.sleep, monotonic=clock.monotonic, tmux_alive=tmux_alive,
        )
        return rc, out.getvalue(), clock

    def test_follow_exits_0_on_successful_completion(self):
        self.write_transcript([assistant_line("done"), result_line()])
        self.write_manifest()
        probe_calls = []
        rc, out, clock = self.follow(lambda name: probe_calls.append(name) or True)
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed"])
        self.assertEqual(clock.sleeps, [])  # exits without staying resident
        self.assertEqual(probe_calls, [])  # terminal found before any probe

    def test_follow_exits_1_on_unsuccessful_completion(self):
        self.write_transcript([result_line(subtype="error_max_turns", is_error=True)])
        self.write_manifest()
        rc, out, _ = self.follow(lambda name: True)
        self.assertEqual(rc, 1)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed_error"])

    def test_follow_picks_up_late_result_and_exits(self):
        self.write_transcript([assistant_line("working")])
        self.write_manifest()
        clock = FakeClock()
        original_sleep = clock.sleep

        def sleep_and_finish(seconds):
            original_sleep(seconds)
            if len(clock.sleeps) == 2:  # result arrives after two polls
                with self.transcript.open("a", encoding="utf-8") as fh:
                    fh.write(result_line() + "\n")

        clock.sleep = sleep_and_finish
        rc, out, clock = self.follow(lambda name: True, clock=clock)
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed"])
        self.assertGreaterEqual(len(clock.sleeps), 2)

    def test_exact_lane_disappearance_becomes_one_interrupted_event(self):
        self.write_transcript([assistant_line("working")])
        self.write_manifest(tmux_session="ex-lane1")
        probe_names = []

        def probe(name):
            probe_names.append(name)
            return False  # this exact lane has ended

        rc, out, clock = self.follow(
            probe, extra=["--poll-interval", "1", "--settle-seconds", "3"]
        )
        self.assertEqual(rc, 1)
        events = events_of(out)
        self.assertEqual([e["event"] for e in events], ["interrupted"])
        self.assertEqual(events[0]["tmux_session"], "ex-lane1")
        # Only the manifest's exact session identity was ever probed.
        self.assertEqual(set(probe_names), {"ex-lane1"})
        # The settle window really elapsed before the claim.
        self.assertGreaterEqual(clock.now, 3.0)

    def test_transcript_growth_resets_the_settle_window(self):
        self.write_transcript([assistant_line("working")])
        self.write_manifest(tmux_session="ex-lane1")
        clock = FakeClock()
        original_sleep = clock.sleep
        state = {"grown": False}

        def sleep_and_grow(seconds):
            original_sleep(seconds)
            if len(clock.sleeps) == 3 and not state["grown"]:
                state["grown"] = True  # a late flush lands mid-settle
                with self.transcript.open("a", encoding="utf-8") as fh:
                    fh.write(result_line() + "\n")

        clock.sleep = sleep_and_grow
        rc, out, clock = self.follow(
            lambda name: False, clock=clock,
            extra=["--poll-interval", "1", "--settle-seconds", "5"],
        )
        # The late result wins over an interruption claim.
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed"])

    def test_inconclusive_probe_never_declares_interruption(self):
        self.write_transcript([assistant_line("working")])
        self.write_manifest(tmux_session="ex-lane1")
        clock = FakeClock()
        original_sleep = clock.sleep

        def sleep_and_finish(seconds):
            original_sleep(seconds)
            if len(clock.sleeps) == 6:
                with self.transcript.open("a", encoding="utf-8") as fh:
                    fh.write(result_line() + "\n")

        clock.sleep = sleep_and_finish
        rc, out, clock = self.follow(
            lambda name: None,  # probe failed: proves nothing
            clock=clock, extra=["--poll-interval", "1", "--settle-seconds", "2"],
        )
        self.assertEqual(rc, 0)
        self.assertEqual([e["event"] for e in events_of(out)], ["completed"])

    def test_no_tmux_identity_disables_interruption(self):
        self.write_transcript([assistant_line("working")])
        self.write_manifest(tmux_session=None)
        clock = FakeClock()
        original_sleep = clock.sleep

        def sleep_and_finish(seconds):
            original_sleep(seconds)
            if len(clock.sleeps) == 8:
                with self.transcript.open("a", encoding="utf-8") as fh:
                    fh.write(result_line() + "\n")

        clock.sleep = sleep_and_finish
        probe_calls = []
        rc, out, _ = self.follow(
            lambda name: probe_calls.append(name) or False, clock=clock,
            extra=["--poll-interval", "1", "--settle-seconds", "1"],
        )
        self.assertEqual(rc, 0)  # only the terminal result ended the follow
        self.assertEqual(probe_calls, [])  # nothing was ever probed


class TestSessionSeparation(WatchdogFixture):
    def test_transcript_session_mismatch_fails_closed(self):
        self.write_transcript([assistant_line("hi", sid=OTHER_SID), result_line(sid=OTHER_SID)])
        self.write_manifest(session_id=SID)
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("does not match", err)

    def test_state_from_another_session_fails_closed(self):
        state_file = self.base / "state.json"
        # Lane A emits and persists state.
        transcript_a = self.write_transcript(
            [system_line("model_fallback", sid=OTHER_SID, model=SONNET)],
            path=self.base / f"{OTHER_SID}.jsonl",
        )
        manifest_a = self.write_manifest(
            path=self.base / "manifest-a.json", transcript=transcript_a,
            session_id=OTHER_SID,
        )
        rc, out, _ = run_cli(["--manifest", str(manifest_a), "--once",
                              "--state-file", str(state_file)])
        self.assertEqual(rc, 0)
        self.assertEqual(len(events_of(out)), 1)
        # Lane B must not reuse lane A's dedupe state.
        self.write_transcript([system_line("model_fallback", model=SONNET)])
        self.write_manifest()
        rc, out, err = self.once(["--state-file", str(state_file)])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("different lane/session", err)

    def test_separate_lanes_with_own_state_do_not_collide(self):
        # Same event shape in two sessions: each emits its own event once.
        transcript_a = self.write_transcript(
            [system_line("session_paused", sid=OTHER_SID)],
            path=self.base / f"{OTHER_SID}.jsonl",
        )
        # separate manifest files in separate dirs -> separate default state
        dir_a = self.base / "lane-a"
        dir_a.mkdir()
        manifest_a = self.write_manifest(
            path=dir_a / "manifest.json", transcript=transcript_a,
            session_id=OTHER_SID,
        )
        rc_a, out_a, _ = run_cli(["--manifest", str(manifest_a), "--once"])
        self.assertEqual(rc_a, 0)
        self.assertEqual(len(events_of(out_a)), 1)
        self.write_transcript([system_line("session_paused")])
        dir_b = self.base / "lane-b"
        dir_b.mkdir()
        manifest_b = self.write_manifest(path=dir_b / "manifest.json")
        rc_b, out_b, _ = run_cli(["--manifest", str(manifest_b), "--once"])
        self.assertEqual(rc_b, 0)
        self.assertEqual(len(events_of(out_b)), 1)  # not suppressed by lane A


class TestStateHygiene(WatchdogFixture):
    def test_state_and_events_contain_no_payload(self):
        self.write_transcript(
            [
                assistant_line(f"assistant text {SENTINEL}"),
                user_line(f"tool result {SENTINEL}"),
                json.dumps(
                    {
                        "type": "assistant",
                        "session_id": SID,
                        "message": {
                            "id": "msg_02",
                            "model": FABLE,
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "Bash",
                                    "input": {"command": f"echo {SENTINEL}"},
                                }
                            ],
                        },
                    }
                ),
                system_line("model_fallback", model=SONNET),
                result_line(),
            ]
        )
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0)
        self.assertNotIn(SENTINEL, out)
        state_path = self.base / "watchdog.state.json"
        self.assertTrue(state_path.is_file())
        state_text = state_path.read_text(encoding="utf-8")
        self.assertNotIn(SENTINEL, state_text)
        state = json.loads(state_text)
        self.assertEqual(sorted(state), ["emitted", "run_id", "schema_version",
                                         "session_id"])
        for key in state["emitted"]:
            self.assertNotIn(SENTINEL, key)

    def test_no_state_write_when_nothing_emitted(self):
        self.write_transcript([assistant_line("quiet")])
        self.write_manifest()
        rc, out, _ = self.once()
        self.assertEqual(rc, 0)
        self.assertFalse((self.base / "watchdog.state.json").exists())

    def test_symlinked_state_file_fails_closed(self):
        self.write_transcript([assistant_line("hi"), result_line()])
        self.write_manifest()
        real_state = self.base / "elsewhere.json"
        real_state.write_text("{}", encoding="utf-8")
        os.symlink(real_state, self.base / "watchdog.state.json")
        rc, out, err = self.once()
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("symlink", err)

    def test_relative_state_file_fails_closed(self):
        self.write_transcript([assistant_line("hi")])
        self.write_manifest()
        rc, out, err = self.once(["--state-file", "state.json"])
        self.assertEqual(rc, 2)
        self.assertIn("absolute", err)


class TestTerminalUsage(WatchdogFixture):
    """0.3.0b1: terminal events carry the bounded usage summary when it is
    structurally available — and never invent one when it is missing or
    malformed. Events/state still carry no paths, prompt text, result
    text, or tool payloads."""

    USAGE = {
        FABLE: {"inputTokens": 5, "outputTokens": 7,
                "cacheReadInputTokens": 11, "cacheCreationInputTokens": 13,
                "webSearchRequests": 1, "costUSD": 0.25},
        SONNET: {"inputTokens": 2, "outputTokens": 3,
                 "cacheReadInputTokens": 4, "cacheCreationInputTokens": 5,
                 "webSearchRequests": 0, "costUSD": 0.75},
    }
    EXPECTED = {
        "input_tokens": 7,
        "output_tokens": 10,
        "cache_read_input_tokens": 15,
        "cache_creation_input_tokens": 18,
        "web_search_requests": 1,
        "total_cost_usd": 1.0,
    }

    def result_with_usage(self, usage, subtype="success", is_error=False):
        obj = json.loads(result_line(subtype=subtype, is_error=is_error))
        obj["modelUsage"] = usage
        return json.dumps(obj)

    def once(self):
        return run_cli(["--manifest", str(self.manifest), "--once"])

    def completed_events(self, out, kind="completed"):
        return [e for e in events_of(out) if e["event"] == kind]

    def test_completed_event_carries_aggregated_usage(self):
        self.write_transcript([
            assistant_line("done"), self.result_with_usage(self.USAGE),
        ])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0, err)
        (completed,) = self.completed_events(out)
        self.assertEqual(completed["usage"], self.EXPECTED)
        self.assertNotIn(SENTINEL, out)

    def test_completed_error_event_carries_usage_too(self):
        self.write_transcript([
            assistant_line("partial"),
            self.result_with_usage(self.USAGE,
                                   subtype="error_during_execution",
                                   is_error=True),
        ])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 1, err)
        (completed,) = self.completed_events(out, "completed_error")
        self.assertEqual(completed["usage"], self.EXPECTED)

    def test_missing_usage_makes_no_usage_claim(self):
        self.write_transcript([assistant_line("done"), result_line()])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0, err)
        (completed,) = self.completed_events(out)
        self.assertNotIn("usage", completed)

    def test_malformed_usage_is_never_invented(self):
        self.write_transcript([
            assistant_line("done"),
            self.result_with_usage({FABLE: {"inputTokens": "corrupt"}}),
        ])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0, err)
        (completed,) = self.completed_events(out)
        self.assertNotIn("usage", completed)

    def test_usage_events_dedupe_and_state_stays_hygienic(self):
        self.write_transcript([
            assistant_line("done"), self.result_with_usage(self.USAGE),
        ])
        self.write_manifest()
        rc, out, err = self.once()
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.completed_events(out))
        # A second scan of the unchanged lane emits nothing new.
        rc, out, err = self.once()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "")
        # Dedupe state carries identity + event keys only: no usage
        # numbers, no cost, no transcript content.
        state_text = (self.base / "watchdog.state.json").read_text("utf-8")
        for banned in ("usage", "total_cost_usd", "0.25", "costUSD", SENTINEL):
            self.assertNotIn(banned, state_text)


if __name__ == "__main__":
    unittest.main()
