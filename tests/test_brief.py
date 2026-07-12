"""Bounded brief contract (Task 3)."""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session.brief import (
    BriefError,
    parse_task_file,
    parse_task_text,
    render_brief,
)
from fable_session.config import Profile, ProjectConfig

PRODUCT = "Internal data dashboard built with Vue and FastAPI."

VALID_TASK = textwrap.dedent(
    """\
    # Task: add export endpoint

    ## Goal
    Add a CSV export endpoint for the station table without changing auth.

    ## Checks
    - python3 -m unittest discover -s tests
    - manual smoke of /api/export

    ## Boundaries
    - do not touch deploy scripts
    - no new dependencies

    ## Report
    - changed files
    - test output

    ## Docs
    - docs/api-conventions.md
    - /srv/example-project/README.md
    """
)


class BriefFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.task_path = self.base / "task.md"
        self.task_path.write_text(VALID_TASK, encoding="utf-8")
        self.project = ProjectConfig(
            name="example",
            repo=self.repo,
            profile_relpath="agent-context/profiles/fable-5.toml",
            profile_path=self.repo / "agent-context/profiles/fable-5.toml",
            model="claude-fable-5",
            effort="high",
            fallback="stop",
            permission_mode="acceptEdits",
            tmux_prefix="ex-",
        )
        self.profile = Profile(
            version=1,
            product=PRODUCT,
            context_mode="append",
            max_brief_bytes=2048,
            allowed_roots=("backend", "frontend", "tests", "docs"),
            source_sha256="0" * 64,
        )

    def rewrite_task(self, content: str):
        self.task_path.write_text(content, encoding="utf-8")

    def build(self):
        return render_brief(self.project, self.profile, parse_task_file(self.task_path))


class TestParseTaskFile(BriefFixture):
    def test_sections_parse(self):
        task = parse_task_file(self.task_path)
        self.assertEqual(task.title, "Task: add export endpoint")
        self.assertIn("CSV export endpoint", task.goal)
        self.assertEqual(len(task.checks), 2)
        self.assertEqual(len(task.boundaries), 2)
        self.assertEqual(len(task.report), 2)
        self.assertEqual(task.docs, (
            "docs/api-conventions.md",
            "/srv/example-project/README.md",
        ))

    def test_missing_required_sections_fail(self):
        for section in ("Goal", "Checks", "Boundaries", "Report"):
            content = VALID_TASK.replace(f"## {section}", f"## skipped-{section}")
            self.rewrite_task(content)
            with self.assertRaises(BriefError, msg=f"missing {section} accepted"):
                parse_task_file(self.task_path)

    def test_missing_task_file_fails(self):
        with self.assertRaisesRegex(BriefError, "task file not found"):
            parse_task_file(self.base / "absent.md")

    def test_secret_in_task_fails(self):
        # Fixture composed at runtime so this tracked file never contains a
        # credential-shaped literal (public readiness scan).
        self.rewrite_task(VALID_TASK + "\napi_key = sk-" + "ant-abcdefghij1234\n")
        with self.assertRaisesRegex(BriefError, "secret-shaped content"):
            parse_task_file(self.task_path)

    def test_parse_task_text_scans_the_given_text(self):
        # Read-once contract: callers hand over the exact bytes they will
        # launch; parsing and secret scanning happen on that same text.
        task = parse_task_text(VALID_TASK, self.task_path)
        self.assertIn("CSV export endpoint", task.goal)
        with self.assertRaisesRegex(BriefError, "secret-shaped content"):
            parse_task_text(
                VALID_TASK + "\napi_key = sk-" + "ant-abcdefghij1234\n",
                self.task_path,
            )

    def test_docs_must_be_bare_paths_not_copied_content(self):
        pasted = (
            "## Docs\n- The API conventions doc says that every endpoint must "
            "declare its auth scope and version header before merge."
        )
        self.rewrite_task(VALID_TASK.split("## Docs")[0] + pasted + "\n")
        with self.assertRaisesRegex(BriefError, "not a bare path"):
            parse_task_file(self.task_path)


class TestRenderBrief(BriefFixture):
    def test_brief_starts_with_product_sentence(self):
        self.assertTrue(self.build().startswith(PRODUCT))

    def test_brief_is_stable_for_identical_inputs(self):
        self.assertEqual(self.build(), self.build())

    def test_brief_contains_bounded_fields(self):
        brief = self.build()
        self.assertIn(f"Work area: {self.repo}", brief)
        self.assertIn("backend, frontend, tests, docs", brief)
        self.assertIn("- python3 -m unittest discover -s tests", brief)
        self.assertIn("- do not touch deploy scripts", brief)
        self.assertIn("- changed files", brief)

    def test_docs_referenced_by_path_only(self):
        brief = self.build()
        self.assertIn("- docs/api-conventions.md", brief)
        self.assertIn("intentionally not restated", brief)

    def test_oversized_brief_fails(self):
        small = Profile(
            version=1,
            product=PRODUCT,
            context_mode="append",
            max_brief_bytes=256,
            allowed_roots=("backend",),
            source_sha256="0" * 64,
        )
        with self.assertRaisesRegex(BriefError, "exceeding max_brief_bytes=256"):
            render_brief(self.project, small, parse_task_file(self.task_path))

    def test_missing_template_fails(self):
        with self.assertRaisesRegex(BriefError, "template not found"):
            render_brief(
                self.project,
                self.profile,
                parse_task_file(self.task_path),
                template_path=self.base / "absent.md",
            )

    def test_template_replaced_by_directory_is_brief_error(self):
        # is_file()-then-read would race; reading a directory must surface as
        # a handled BriefError, never a raw OSError traceback.
        template_dir = self.base / "template-dir"
        template_dir.mkdir()
        with self.assertRaisesRegex(BriefError, "cannot read brief template"):
            render_brief(
                self.project,
                self.profile,
                parse_task_file(self.task_path),
                template_path=template_dir,
            )

    def test_template_read_race_is_brief_error(self):
        # The template becomes unreadable between any precheck and the read.
        template = self.base / "template.md"
        template.write_text("{product}\n", encoding="utf-8")
        task = parse_task_file(self.task_path)
        real_read_text = Path.read_text

        def racing(path, *a, **kw):
            if path == template:
                raise PermissionError(13, "Permission denied")
            return real_read_text(path, *a, **kw)

        with mock.patch.object(Path, "read_text", racing):
            with self.assertRaisesRegex(BriefError, "cannot read brief template"):
                render_brief(self.project, self.profile, task,
                             template_path=template)

    def test_non_utf8_template_is_brief_error(self):
        template = self.base / "template.md"
        template.write_bytes(b"\xff\xfe not utf-8")
        with self.assertRaisesRegex(BriefError, "cannot read brief template"):
            render_brief(
                self.project,
                self.profile,
                parse_task_file(self.task_path),
                template_path=template,
            )


if __name__ == "__main__":
    unittest.main()
