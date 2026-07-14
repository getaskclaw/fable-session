"""Full-history public-readiness scan contract (0.3.0b1).

`tests/full_history_readiness_check.py` must scan EVERY tracked blob in
EVERY commit reachable from HEAD — not just the current tree — reusing the
tracked-tree checker's internal-identifier and credential-pattern policy,
and fail on any historical blob that violates it. This is the release gate
that makes "one reviewed clean root commit" a verifiable claim for the
exact history being published.

Negative cases run against disposable git repositories: a blob that was
added and later deleted must still fail the scan, because a public push
publishes the whole history, not the final tree.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECKER = REPO / "tests" / "full_history_readiness_check.py"


def run_checker(repo_path):
    return subprocess.run(
        [sys.executable, str(CHECKER), str(repo_path)],
        capture_output=True, text=True,
    )


class DisposableHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fs-history-scan-")
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")

    def git(self, *argv):
        subprocess.run(["git", "-C", str(self.repo), *argv], check=True,
                       capture_output=True)

    def commit_file(self, name, text, message):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def remove_file(self, name, message):
        self.git("rm", "-q", name)
        self.git("commit", "-q", "-m", message)


class TestCheckerOnThisRepository(unittest.TestCase):
    def test_checker_exists_and_passes_on_this_history(self):
        self.assertTrue(CHECKER.is_file(),
                        "tests/full_history_readiness_check.py is missing")
        proc = run_checker(REPO)
        self.assertEqual(
            proc.returncode, 0,
            f"full-history scan failed:\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("FULL-HISTORY READINESS: PASS", proc.stdout)

    def test_checker_reports_commit_and_blob_coverage(self):
        proc = run_checker(REPO)
        self.assertEqual(proc.returncode, 0)
        # The PASS line proves it really walked history, not just HEAD.
        self.assertRegex(proc.stdout, r"[1-9]\d* commit")
        self.assertRegex(proc.stdout, r"[1-9]\d* unique blob")


class TestHistoricalLeaksFail(DisposableHistory):
    def test_clean_history_passes(self):
        self.commit_file("README.md", "clean beginnings\n", "init")
        self.commit_file("src/x.py", "print('ok')\n", "code")
        proc = run_checker(self.repo)
        self.assertEqual(proc.returncode, 0,
                         f"{proc.stdout}\n{proc.stderr}")

    def test_internal_identifier_in_a_deleted_file_still_fails(self):
        needle = "compute" + "box"
        self.commit_file("README.md", "clean\n", "init")
        self.commit_file("notes.txt", f"path /home/{needle}/x\n", "oops")
        self.remove_file("notes.txt", "scrub the tree (history keeps it)")
        proc = run_checker(self.repo)
        self.assertEqual(proc.returncode, 1,
                         "a scrubbed tree must not hide a dirty history")
        self.assertIn("internal identifier", proc.stdout)
        self.assertIn("notes.txt", proc.stdout)

    def test_credential_shaped_blob_in_an_old_revision_fails(self):
        # Composed at runtime — and not assigned to a credential-named
        # variable — so this tracked file never matches the scan itself.
        sample = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
        self.commit_file("README.md", "clean\n", "init")
        self.commit_file("conf.py", f"# {sample}\n", "leak")
        self.commit_file("conf.py", "# rotated away\n", "fix in tree only")
        proc = run_checker(self.repo)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("credential-shaped", proc.stdout)

    def test_stale_license_placeholder_in_history_fails(self):
        stale = "propri" + "etary"
        self.commit_file("README.md", "clean\n", "init")
        self.commit_file("LICENSE", f"This is {stale} software.\n", "old license")
        self.commit_file("LICENSE", "MIT License\n", "relicense")
        proc = run_checker(self.repo)
        self.assertEqual(proc.returncode, 1)

    def test_not_a_git_repository_is_an_execution_error(self):
        empty = Path(self.tmp.name) / "not-a-repo"
        empty.mkdir()
        proc = run_checker(empty)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
