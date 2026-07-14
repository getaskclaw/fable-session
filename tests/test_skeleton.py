"""Skeleton sanity tests: package imports and the watchdog stub contract."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import fable_session
from fable_session import brief, config, jsonl, runner, state, watchdog


class TestSkeleton(unittest.TestCase):
    def test_package_version(self):
        self.assertEqual(fable_session.__version__, "0.3.0b1")

    def test_modules_import(self):
        for module in (config, brief, runner, state, jsonl, watchdog):
            self.assertTrue(module.__doc__)

    def test_watchdog_requires_arguments(self):
        # Task 7 replaced the stub: the command is real now, and with no
        # arguments it is a usage error (exit 2), never a silent success.
        import contextlib
        import io

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = watchdog.main([])
        self.assertEqual(rc, 2)
        self.assertIn("--manifest", stderr.getvalue())

    def test_jsonl_delivers_audit_and_lifecycle_slices(self):
        # Task 6 slice: model-purity audit. Task 7 slice: the lifecycle scan
        # the exact-lane watchdog is built on (same evidence rules).
        self.assertTrue(callable(jsonl.audit_transcript))
        self.assertTrue(callable(jsonl.scan_lifecycle))


if __name__ == "__main__":
    unittest.main()
