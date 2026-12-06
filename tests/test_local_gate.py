# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""templates/hooks: the pre-push hook, the ci-local-gate runner and the installer.

What these tests hold: a push is refused unless the full local gate passed on
the tree being pushed (a stamp in the clone's git directory, shared by its
worktrees); the stamp is written only after every `full` step passed on a clean
working tree, because a pass over uncommitted files says nothing about the
commit; the declared `fast` command runs on every push; CI_LOCAL_SKIP=1 is the
human's escape; the installer never leaves an empty hook behind. Real git
repositories and a real `git push` to a bare remote; only `gh` is fake.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest

from steps import ROOT, Runner

HOOKS = ROOT / "templates/hooks"
PRE_PUSH = HOOKS / "pre-push"
GATE = HOOKS / "ci-local-gate"
INSTALL = HOOKS / "install.sh"
ZEROS = "0" * 40


class Repo(unittest.TestCase):
    def setUp(self):
        self.r = Runner(self, [[f"contents/templates/hooks/{f}\\?ref=main ", {"text": (HOOKS / f).read_text()}]
                               for f in ("pre-push", "ci-local-gate")])
        self.env = self.r.env(HOME=str(self.r.tmp), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                              GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.repo = self.r.tmp / "app"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "commit.gpgsign", "false")
        self.declare('fast = "true"\nfull = "true"\n')

    def git(self, *args, cwd=None, check=True):
        p = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True)
        if check:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def declare(self, toml):
        (self.repo / ".airia-ci").mkdir(exist_ok=True)
        (self.repo / ".airia-ci/local-gate.toml").write_text(toml)
        self.commit()

    def commit(self, name="f.txt", text=None):
        (self.repo / name).write_text(text or f"{name} {time.monotonic_ns()}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD").stdout.strip()

    def tree(self, rev="HEAD"):
        return self.git("rev-parse", f"{rev}^{{tree}}").stdout.strip()

    def gate(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(GATE), *args], cwd=cwd or self.repo, env=self.env,
                              capture_output=True, text=True)

    def stamp(self):
        return self.repo / ".git/ci-local" / self.tree()

    def hook(self, lines, **env):
        stdin = "".join(f"refs/heads/b {sha} refs/heads/b {old}\n" for sha, old in lines)
        return self.r.script(PRE_PUSH, cwd=self.repo, stdin=stdin, **{**self.env, **env})


class TheRunner(Repo):
    def test_a_passing_full_gate_stamps_the_tree_with_each_step_timed(self):
        self.declare('full = ["echo one", "echo two"]\n')
        p = self.gate()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"ok\s+\d+\.\ds  echo one")
        self.assertRegex(p.stdout, r"ok\s+\d+\.\ds  echo two")
        self.assertIn(f"stamped tree {self.tree()[:12]}", p.stdout)
        self.assertTrue(self.stamp().is_file())
        self.assertIn(self.git("rev-parse", "HEAD").stdout.strip(), self.stamp().read_text())

    def test_a_failing_step_stops_the_gate_and_writes_no_stamp(self):
        self.declare('full = ["true", "exit 3", "touch never-ran"]\n')
        p = self.gate()
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stdout, r"FAIL\s+\d+\.\ds  exit 3")
        self.assertFalse((self.repo / "never-ran").exists())
        self.assertFalse(self.stamp().exists())
        self.assertIn("no stamp written", p.stderr)

    def test_a_dirty_working_tree_runs_nothing_and_stamps_nothing(self):
        self.declare('full = "touch ran"\n')
        for dirty in (lambda: (self.repo / "f.txt").write_text("changed\n"), lambda: (self.repo / "new.txt").write_text("x\n")):
            dirty()
            p = self.gate()
            self.assertEqual(p.returncode, 2)
            self.assertIn("working tree is not clean", p.stderr)
            self.assertFalse((self.repo / "ran").exists())
            self.git("checkout", "-q", "--", ".")
            self.git("clean", "-fdq")

    def test_a_step_that_changes_the_tree_gets_no_stamp(self):
        for step in ("echo more >> f.txt", "touch generated.txt"):
            self.declare(f'full = "{step}"\n')
            p = self.gate()
            self.assertEqual(p.returncode, 2, step)
            self.assertIn("a step changed the working tree", p.stderr)
            self.assertFalse(self.stamp().exists())
            self.git("checkout", "-q", "--", ".")
            self.git("clean", "-fdq")

    def test_ignored_files_do_not_make_the_tree_dirty_and_steps_run_from_the_root(self):
        (self.repo / ".gitignore").write_text("junk\n")
        self.declare('full = "pwd > ../where"\n')
        (self.repo / "junk").write_text("x")
        (self.repo / "sub").mkdir()
        p = self.gate(cwd=self.repo / "sub")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.r.tmp / "where").read_text().strip(), str(self.repo.resolve()))

    def test_the_stamp_is_the_trees_so_an_amend_keeps_it_and_a_worktree_shares_it(self):
        self.assertEqual(self.gate().returncode, 0)
        self.git("commit", "-q", "--amend", "-m", "reworded")
        self.assertEqual(self.gate("check", self.tree()).returncode, 0)
        other = self.r.tmp / "wt"
        self.git("worktree", "add", "-q", str(other), "-b", "other")
        self.assertEqual(self.gate("check", self.tree(), cwd=other).returncode, 0)
        self.commit()
        p = self.gate("check", self.tree(), cwd=other.parent / "app")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no pass stamp for tree", p.stderr)

    def test_fast_runs_the_declared_command_and_reports_its_failure(self):
        self.declare('fast = ["touch a", "touch b"]\n')
        self.assertEqual(self.gate("fast").returncode, 0)
        self.assertTrue((self.repo / "b").exists())
        self.declare('fast = "exit 4"\n')
        p = self.gate("fast")
        self.assertEqual(p.returncode, 1)
        self.assertIn("the fast command failed", p.stderr)

    def test_a_missing_or_broken_declaration_is_an_error_not_a_pass(self):
        for toml, message in [(None, "local-gate.toml is missing"), ("full = [", "not valid TOML"),
                              ('fast = "true"\n', "needs `full`"), ("full = []\n", "needs `full`"),
                              ("full = [1]\n", "needs `full`"), ('full = " "\n', "needs `full`")]:
            if toml is None:
                self.git("rm", "-q", "-r", ".airia-ci")
            else:
                self.declare(toml)
            p = self.gate()
            self.assertEqual(p.returncode, 2, toml)
            self.assertIn(message, p.stderr)
            self.assertFalse(self.stamp().exists())

    def test_usage_and_a_directory_that_is_not_a_repository_exit_2(self):
        for args in (["bogus"], ["fast", "x"], ["check"]):
            p = self.gate(*args)
            self.assertEqual((p.returncode, "usage" in p.stderr), (2, True), args)
        p = self.gate(cwd=self.r.tmp)
        self.assertEqual(p.returncode, 2)
        self.assertIn("git rev-parse", p.stderr)


class ThePrePushHook(Repo):
    def setUp(self):
        super().setUp()
        self.base = self.git("rev-parse", "HEAD").stdout.strip()
        self.head = self.commit()

    def test_a_push_without_a_stamp_is_refused_with_the_command_to_run(self):
        p = self.hook([(self.head, ZEROS)])
        self.assertEqual(p.returncode, 1)
        self.assertIn("no pass stamp for tree", p.stderr)
        self.assertIn("pre-push: refused. Run the full local gate", p.stderr)
        self.assertIn(f"python3 \"{HOOKS}/ci-local-gate\"", p.stderr)

    def test_a_push_of_a_stamped_tree_goes_through(self):
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.hook([(self.head, ZEROS)]).returncode, 0)

    def test_every_pushed_ref_needs_its_stamp(self):
        self.assertEqual(self.gate().returncode, 0)
        self.git("checkout", "-q", "-b", "side")
        other = self.commit()
        p = self.hook([(self.head, ZEROS), (other, ZEROS)])
        self.assertEqual(p.returncode, 1)
        self.assertIn(f"{self.tree('side')[:12]}", p.stderr)
        self.assertNotIn(self.tree("main")[:12], p.stderr)

    def test_a_ref_deletion_pushes_no_commit_and_needs_no_stamp(self):
        self.assertEqual(self.hook([(ZEROS, self.base)]).returncode, 0)
        self.assertEqual(self.hook([]).returncode, 0)

    def test_the_fast_command_runs_first_and_a_failure_refuses_the_push(self):
        self.declare('fast = "touch fast-ran; exit 5"\nfull = "true"\n')
        self.assertEqual(self.gate().returncode, 0)
        p = self.hook([("HEAD", ZEROS)])
        self.assertEqual(p.returncode, 1)
        self.assertTrue((self.repo / "fast-ran").exists())
        self.assertIn("the fast command failed", p.stderr)
        self.assertNotIn("no pass stamp", p.stderr)

    def test_the_fast_command_cannot_swallow_the_pushed_refs(self):
        self.declare('fast = "cat > /dev/null"\nfull = "true"\n')
        self.assertEqual(self.gate().returncode, 0)
        head = self.git("rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.hook([(head, ZEROS)]).returncode, 0)
        (self.repo / "g").write_text("g")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "unstamped")
        self.assertEqual(self.hook([("HEAD", ZEROS)]).returncode, 1, "the refs were still read, so the missing stamp is seen")

    def test_ci_local_skip_lets_a_human_through_and_says_so(self):
        p = self.hook([(self.head, ZEROS)], CI_LOCAL_SKIP="1")
        self.assertEqual(p.returncode, 0)
        self.assertIn("CI_LOCAL_SKIP=1", p.stderr)

    def test_only_the_value_1_skips(self):
        self.assertEqual(self.hook([(self.head, ZEROS)], CI_LOCAL_SKIP="0").returncode, 1)

    def test_a_repository_that_declares_nothing_is_not_gated(self):
        self.git("rm", "-q", "-r", ".airia-ci")
        self.git("commit", "-q", "-m", "drop")
        p = self.hook([("HEAD", ZEROS)])
        self.assertEqual(p.returncode, 0)
        self.assertIn("no local gate declared", p.stderr)

    def test_a_real_push_is_refused_then_allowed_once_the_gate_stamped_it(self):
        remote = self.r.tmp / "remote.git"
        self.git("init", "-q", "--bare", str(remote), cwd=self.r.tmp)
        self.git("remote", "add", "origin", str(remote))
        hooks = self.r.tmp / "hooks"
        hooks.mkdir()
        for f in ("pre-push", "ci-local-gate"):
            (hooks / f).write_text((HOOKS / f).read_text())
            (hooks / f).chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        refused = self.git("push", "-q", "origin", "main", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("pre-push: refused", refused.stderr)
        self.assertEqual(self.gate().returncode, 0)
        self.git("push", "-q", "origin", "main")
        self.assertEqual(self.git("rev-parse", "main", cwd=remote).stdout.strip(), self.head)
        self.git("push", "-q", "origin", "--delete", "main", check=False)


class TheInstaller(Repo):
    def install(self, **env):
        return self.r.script(INSTALL, cwd=self.repo, **{**self.env, **env})

    def test_it_fetches_both_files_executable_and_points_hooks_path_at_them(self):
        p = self.install()
        self.assertEqual(p.returncode, 0, p.stderr)
        d = (self.repo / ".git/airia-ci-hooks").resolve()
        for f in ("pre-push", "ci-local-gate"):
            self.assertEqual((d / f).read_text(), (HOOKS / f).read_text())
            self.assertTrue(os.access(d / f, os.X_OK))
            self.assertFalse((d / f"{f}.new").exists())
        self.assertEqual(self.git("config", "--get", "core.hooksPath").stdout.strip(), str(d))
        self.assertIn("pre-push gate installed", p.stdout)
        self.assertEqual(self.install().returncode, 0, "a second run updates in place")

    def test_it_refuses_a_hooks_path_that_is_somewhere_else(self):
        self.git("config", "core.hooksPath", "/elsewhere")
        p = self.install()
        self.assertEqual(p.returncode, 2)
        self.assertIn("core.hooksPath is already /elsewhere", p.stderr)
        self.assertFalse((self.repo / ".git/airia-ci-hooks/pre-push").exists())

    def test_a_failed_download_leaves_no_hook_and_no_hooks_path(self):
        self.r.rules([["contents/", {"exit": 1, "stderr": "gh: HTTP 404"}]])
        p = self.install()
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.repo / ".git/airia-ci-hooks/pre-push").exists())
        self.assertEqual(self.git("config", "--get", "core.hooksPath", check=False).stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
