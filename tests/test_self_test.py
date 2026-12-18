# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""self-test's `actions` job reads `unittest`'s result, on a full run and on a docs-only one (airia-ci#217).

`actions` is a required check, and on a docs-only pull request `unittest` is skipped and has no log. Demanding
one there made every such pull request unmergeable; accepting a skip on any other run would let a change to
ci-results pass unchecked. The shipped step runs against a jobs.md shaped like ci-results writes it.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import unittest

import yaml
from steps import ROOT, Runner

WORKFLOW = ROOT / ".github/workflows/self-test.yml"
STEP = "The finished unittest job is collected with its log"
NO_LOG = "(log unavailable: gh api exited non-zero or wrote nothing)\n"


class UnittestCollected(unittest.TestCase):
    def verdict(self, conclusion: str, log: str, code: str, changes: str = "success") -> int:
        r = Runner(self)
        out = r.tmp / "ci-results"
        (out / "logs").mkdir(parents=True)
        (out / "jobs.md").write_text(
            "| Job | Conclusion | Failed or cancelled steps | Log |\n|---|---|---|---|\n"
            "| changes | success | - | logs/1.log |\n"
            f"| unittest | {conclusion} | - | logs/2.log |\n"
        )
        (out / "logs/1.log").write_text("changes: code=false\n")
        (out / "logs/2.log").write_text(log)
        return r.run(WORKFLOW, STEP, OUT=str(out), COLLECTED="2", CHANGES=changes, CODE=code).returncode

    def test_a_full_run_requires_unittest_success_and_its_log(self):
        self.assertEqual(self.verdict("success", "Ran 12 tests in 1s\n", "true"), 0)
        self.assertNotEqual(self.verdict("success", "nothing ran\n", "true"), 0)
        self.assertNotEqual(self.verdict("skipped", NO_LOG, "true"), 0)
        self.assertNotEqual(self.verdict("failure", "Ran 12 tests in 1s\n", "true"), 0)

    def test_a_docs_only_run_accepts_the_skipped_unittest_without_a_log(self):
        self.assertEqual(self.verdict("skipped", NO_LOG, "false"), 0)
        self.assertNotEqual(self.verdict("failure", NO_LOG, "false"), 0)

    def test_an_unclear_scope_is_treated_as_a_full_run(self):
        # The same fail-open rule as unittest's own `if`: without a successful `changes`, unittest must have run.
        for changes, code in (("failure", "false"), ("success", "")):
            with self.subTest(changes=changes, code=code):
                self.assertNotEqual(self.verdict("skipped", NO_LOG, code, changes), 0)

    def test_the_step_is_handed_what_the_changes_job_said(self):
        # `needs.*` holds direct dependencies only: without `changes` in the list both expressions are empty.
        job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["actions"]
        self.assertIn("changes", job["needs"])
        (step,) = [s for s in job["steps"] if s.get("name") == STEP]
        self.assertEqual(step["env"]["CHANGES"], "${{ needs.changes.result }}")
        self.assertEqual(step["env"]["CODE"], "${{ needs.changes.outputs.code }}")


if __name__ == "__main__":
    unittest.main()
