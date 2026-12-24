"""new_worktree.py accepts the main checkout by commit, not by branch name. Temporary repositories only."""
import contextlib
import io
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/dev/new_worktree.py"))


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


class NewWorktreeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "one")
        git(self.repo, "branch", "dev/2.0")

    def refusal(self, root):
        # The temporary repository has no build inputs, so an accepted checkout stops at the next check.
        err = io.StringIO()
        with mock.patch.dict(SCRIPT["main"].__globals__, ROOT=root), \
             mock.patch.object(sys, "argv", ["new_worktree.py", "feature"]), \
             contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            SCRIPT["main"]()
        return err.getvalue()

    def test_main_branch_on_the_dev_commit_is_accepted(self):
        self.assertIn("Missing integration input", self.refusal(self.repo))

    def test_checkout_on_another_commit_is_refused(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "two")
        self.assertIn("commit as dev/2.0", self.refusal(self.repo))

    def test_missing_dev_branch_is_refused(self):
        git(self.repo, "branch", "-D", "dev/2.0")
        self.assertIn("commit as dev/2.0", self.refusal(self.repo))

    def test_linked_worktree_is_refused(self):
        linked = self.temp / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "other", str(linked))
        self.assertIn("main checkout", self.refusal(linked))


if __name__ == "__main__":
    unittest.main()
