"""Fail-closed prerelease tag <-> package-version consistency gate.

For package version ``0.3.0b1`` exactly one tag may release:
``v0.3.0-beta.1``. The mapping is deterministic and dependency-free
(stdlib only), extends mechanically to later beta numbers
(``X.Y.ZbN`` <-> ``vX.Y.Z-beta.N``), and fails closed on every other
version shape (finals, rc/alpha/dev/post, malformed numbers): anything
the mapping does not recognize must refuse to release, never guess.
"""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load_gate():
    spec = importlib.util.spec_from_file_location(
        "release_tag_check_under_test",
        REPO / "tests" / "release_tag_check.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestBetaVersionToTagMapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = load_gate()

    def test_gate_script_exists(self):
        self.assertTrue((REPO / "tests" / "release_tag_check.py").is_file(),
                        "tests/release_tag_check.py is missing")

    def test_canonical_beta_mapping_is_deterministic(self):
        cases = {
            "0.3.0b1": "v0.3.0-beta.1",
            "0.3.0b2": "v0.3.0-beta.2",
            "0.3.1b1": "v0.3.1-beta.1",
            "0.10.0b3": "v0.10.0-beta.3",
            "1.2.3b10": "v1.2.3-beta.10",
        }
        for version, tag in cases.items():
            with self.subTest(version=version):
                self.assertEqual(self.gate.expected_tag(version), tag)

    def test_non_beta_and_malformed_versions_fail_closed(self):
        for bad in ("0.3.0",          # final: not this gate's business
                    "0.3.0rc1",       # release candidate: unmapped
                    "0.3.0a1",        # alpha: unmapped
                    "0.3.0b1.post1",  # post suffix: unmapped
                    "0.3.0b1.dev1",   # dev suffix: unmapped
                    "0.3.0b01",       # leading zero: not canonical
                    "0.3.0b",         # missing beta number
                    "0.3b1",          # missing patch component
                    "v0.3.0b1",       # a tag is not a version
                    "0.3.0-beta.1",   # a tag-shaped string is not a version
                    "0.3.0b1 ",       # trailing whitespace
                    "",               # empty
                    None):            # not a string
            with self.subTest(version=bad):
                with self.assertRaises(self.gate.ReleaseTagError):
                    self.gate.expected_tag(bad)

    def test_repo_pyproject_pins_the_release_pair(self):
        # The gate reads THIS repository's pyproject: version 0.3.0b1 must
        # map to the checklist's prerelease tag v0.3.0-beta.1.
        version = self.gate.read_package_version()
        self.assertEqual(version, "0.3.0b1")
        self.assertEqual(self.gate.expected_tag(version), "v0.3.0-beta.1")


class TestGateMain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = load_gate()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.gate.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_only_the_canonical_tag_releases(self):
        rc, out, _ = self.run_main("--tag", "v0.3.0-beta.1")
        self.assertEqual(rc, 0, out)
        self.assertIn("v0.3.0-beta.1", out)
        self.assertIn("0.3.0b1", out)

    def test_every_other_tag_is_refused(self):
        for bad in ("v0.3.0b1", "v0.3.0-beta.2", "v0.3.0", "v0.2.0",
                    "0.3.0-beta.1", "v0.3.0-beta.1 ", "V0.3.0-beta.1"):
            with self.subTest(tag=bad):
                rc, _, err = self.run_main("--tag", bad)
                self.assertEqual(rc, 1, f"tag {bad!r} must be refused")
                self.assertIn("refus", err.lower())

    def test_missing_tag_argument_fails(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.gate.main([])

    def test_unmapped_package_version_fails_closed_even_with_its_own_tag(self):
        # A final (or otherwise unmapped) version must refuse EVERY tag:
        # the gate never invents a mapping it was not taught.
        with tempfile.TemporaryDirectory() as tmp:
            pyproject = Path(tmp) / "pyproject.toml"
            pyproject.write_text(
                '[project]\nname = "fable-session"\nversion = "0.4.0"\n',
                encoding="utf-8",
            )
            for tag in ("v0.4.0", "v0.4.0-beta.1"):
                with self.subTest(tag=tag):
                    rc, _, err = self.run_main(
                        "--tag", tag, "--pyproject", str(pyproject)
                    )
                    self.assertEqual(rc, 1)
                    self.assertIn("0.4.0", err)

    def test_missing_or_versionless_pyproject_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.toml"
            rc, _, _ = self.run_main("--tag", "v0.3.0-beta.1",
                                     "--pyproject", str(missing))
            self.assertEqual(rc, 1)
            versionless = Path(tmp) / "pyproject.toml"
            versionless.write_text('[project]\nname = "fable-session"\n',
                                   encoding="utf-8")
            rc, _, _ = self.run_main("--tag", "v0.3.0-beta.1",
                                     "--pyproject", str(versionless))
            self.assertEqual(rc, 1)


class TestReleaseWorkflowRunsTheGate(unittest.TestCase):
    def read(self):
        path = REPO / ".github" / "workflows" / "release.yml"
        self.assertTrue(path.is_file())
        return path.read_text(encoding="utf-8")

    def test_gate_runs_before_gates_build_and_publish(self):
        # Parse the actual step list: matching raw text would hit the same
        # markers in documentation comments before any executable step.
        import yaml

        data = yaml.safe_load(self.read())
        steps = data["jobs"]["prerelease"]["steps"]

        def step_text(step):
            return " ".join(
                str(step.get(key, "")) for key in ("name", "uses", "run")
            )

        gate_steps = [i for i, step in enumerate(steps)
                      if "release_tag_check.py" in str(step.get("run", ""))]
        self.assertEqual(
            len(gate_steps), 1,
            "release.yml must run the tag consistency gate exactly once")
        gate_at = gate_steps[0]
        for step in steps[:gate_at]:
            self.assertTrue(
                str(step.get("uses", "")).startswith(
                    ("actions/checkout@", "actions/setup-python@")),
                "only checkout/setup-python may precede the tag gate, "
                f"found: {step_text(step)!r}")
        for marker in ("compileall", "-m build", "SHA256SUMS",
                       "attest-build-provenance", "action-gh-release"):
            later = [i for i, step in enumerate(steps)
                     if marker in step_text(step)]
            self.assertTrue(later, f"release.yml lost its {marker!r} step")
            self.assertLess(gate_at, min(later),
                            f"tag gate must run before: {marker}")

    def test_gate_checks_the_pushed_tag_name(self):
        self.assertIn("GITHUB_REF_NAME", self.read())


if __name__ == "__main__":
    unittest.main()
