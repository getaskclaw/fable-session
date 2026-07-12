"""Packaging contract (Task 8 slice): the brief template ships inside the
package as importable resource data, so an installed distribution renders
briefs without the source checkout's ``templates/`` directory.
"""

import importlib.resources
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session import brief


class PackagedTemplateTest(unittest.TestCase):
    def test_template_is_an_importable_package_resource(self):
        resource = importlib.resources.files("fable_session").joinpath(
            "templates", "bounded-worker.md"
        )
        self.assertTrue(
            resource.is_file(),
            "bounded-worker.md must be importable package data inside "
            "fable_session, not a file resolved two directories "
            "above the package (checkout-relative lookup breaks installs)",
        )

    def test_default_template_text_reads_the_packaged_resource(self):
        resource = importlib.resources.files("fable_session").joinpath(
            "templates", "bounded-worker.md"
        )
        self.assertEqual(
            brief.default_template_text(),
            resource.read_text(encoding="utf-8"),
        )

    def test_default_template_text_is_a_usable_brief_template(self):
        text = brief.default_template_text()
        self.assertTrue(text.startswith("{product}"))
        for field in ("{goal}", "{work_area}", "{checks}", "{boundaries}",
                      "{report}", "{docs}"):
            self.assertIn(field, text)


if __name__ == "__main__":
    unittest.main()
