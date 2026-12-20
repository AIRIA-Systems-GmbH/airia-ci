# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""The tree-tested action: a push is `tested` only when its tree equals the merged PR head's tree and the same
workflow passed on that head as a pull_request run. Every doubt, an API error included, runs everything.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import unittest

from steps import ROOT, Runner

ACTION = ROOT / ".github/actions/tree-tested/action.yml"
STEP = "Compare the tree with the merged PR head"
MAIN, HEAD = "a" * 40, "b" * 40
TREE, OTHER = "c" * 40, "d" * 40
RUN_URL = "https://github.com/o/r/actions/runs/77"


def pr(number=5, head=HEAD, merge=MAIN, merged="2026-12-20T10:00:00Z"):
    return {"number": number, "merged_at": merged, "merge_commit_sha": merge, "head": {"sha": head}}


def commit(tree):
    return {"tree": {"sha": tree}}


def run(conclusion="success", head=HEAD, event="pull_request", n=1, created="2026-12-20T09:00:00Z"):
    return {"id": 77, "head_sha": head, "event": event, "conclusion": conclusion, "run_number": n,
            "html_url": RUN_URL, "created_at": created}


def artifacts(*names, total=None):
    return {"total_count": len(names) if total is None else total, "artifacts": [{"name": n} for n in names]}


def statuses(*contexts, total=None):
    """The combined-status answer for the PR head: the latest status of each context."""
    return {"total_count": len(contexts) if total is None else total,
            "statuses": [{"context": c, "state": "success"} for c in contexts]}


class TreeTested(unittest.TestCase):
    def check(self, rules, event="push"):
        r = Runner(self, rules)
        p = r.run(ACTION, STEP, EVENT=event, REPO="o/r", SHA=MAIN, WORKFLOW="merge-gates.yml")
        self.assertEqual(p.returncode, 0, "the step reports `false`, it never fails the job: " + p.stderr)
        return r.outputs(), r.summary.read_text(), r.calls()

    def rules(self, prs, main_tree=TREE, head_tree=TREE, runs=None, made=None, marked=None):
        return [
            (f"commits/{HEAD}/status", {"json": statuses("ci/other") if marked is None else marked}),
            ("actions/runs/77/artifacts", {"json": artifacts() if made is None else made}),
            (f"commits/{MAIN}/pulls", {"json": prs}),
            (f"git/commits/{MAIN}", {"json": commit(main_tree)}),
            (f"git/commits/{HEAD}", {"json": commit(head_tree)}),
            ("workflows/merge-gates.yml/runs", {"json": {"workflow_runs": [run()] if runs is None else runs}}),
        ]

    def test_equal_tree_and_a_green_pull_request_run_is_tested_and_names_pr_head_and_run(self):
        out, summary, _ = self.check(self.rules([pr()]))
        self.assertEqual(out["tested"], "true")
        for part in ("PR #5", HEAD[:10], RUN_URL):
            self.assertIn(part, out["reason"])
        self.assertIn(RUN_URL, summary, "the reason is on the step summary")

    def test_the_green_run_is_asked_for_by_head_sha_event_and_status(self):
        _, _, calls = self.check(self.rules([pr()]))
        (q,) = [c["args"][-1] for c in calls if "workflows/merge-gates.yml/runs" in c["args"][-1]]
        for part in (f"head_sha={HEAD}", "event=pull_request", "status=success"):
            self.assertIn(part, q)

    def test_a_different_tree_is_not_tested(self):
        out, _, calls = self.check(self.rules([pr()], head_tree=OTHER))
        self.assertEqual(out["tested"], "false")
        self.assertIn("differs", out["reason"])
        self.assertFalse([c for c in calls if "workflows" in c["args"][-1]], "no run lookup once the trees differ")

    def test_no_pull_request_is_not_tested(self):
        out, _, _ = self.check(self.rules([]))
        self.assertEqual(out["tested"], "false")
        self.assertIn("no merged pull request", out["reason"])

    def test_a_pull_request_that_only_contains_the_commit_is_not_the_merge(self):
        out, _, _ = self.check(self.rules([pr(merge="e" * 40), pr(number=6, merged=None)]))
        self.assertEqual(out["tested"], "false")

    def test_a_red_pull_request_run_is_not_tested(self):
        out, _, _ = self.check(self.rules([pr()], runs=[run("failure")]))
        self.assertEqual(out["tested"], "false")
        self.assertIn("no green pull_request run", out["reason"])

    def test_a_green_run_of_another_head_or_event_is_not_tested(self):
        out, _, _ = self.check(self.rules([pr()], runs=[run(head=OTHER), run(event="push")]))
        self.assertEqual(out["tested"], "false")

    def test_an_api_error_is_never_tested(self):
        for failing in ("commits/%s/pulls", "git/commits/%s", "workflows/merge-gates.yml/runs"):
            rules = self.rules([pr()])
            rules.insert(0, (failing % MAIN if "%s" in failing else failing, {"stderr": "HTTP 502", "exit": 1}))
            with self.subTest(failing=failing):
                out, _, _ = self.check(rules)
                self.assertEqual(out["tested"], "false")
                self.assertIn("could not tell", out["reason"])

    def test_an_unexpected_answer_is_never_tested(self):
        out, _, _ = self.check(self.rules([{"merged_at": "x", "merge_commit_sha": MAIN}]))
        self.assertEqual(out["tested"], "false")

    def test_a_head_with_the_fast_path_status_is_not_tested(self):
        # airia-ci#204: a docs- or records-only run skipped tests, so the push to main must run everything.
        out, _, _ = self.check(self.rules([pr()], marked=statuses("ci/other", "airia-ci/fast-path")))
        self.assertEqual(out["tested"], "false")
        self.assertIn("took a fast path", out["reason"])

    def test_the_fast_path_status_is_read_from_the_pr_head_commit(self):
        _, _, calls = self.check(self.rules([pr()]))
        self.assertTrue([c for c in calls if c["args"][-1].startswith(f"repos/o/r/commits/{HEAD}/status")])

    def test_a_head_without_the_fast_path_status_is_tested(self):
        for marked in (statuses(), statuses("ci/other", "airia-ci/fast-pathy")):
            with self.subTest(marked=marked):
                out, _, _ = self.check(self.rules([pr()], marked=marked))
                self.assertEqual(out["tested"], "true")

    def test_a_legacy_artifact_marker_is_still_read_so_the_transition_is_conservative(self):
        out, _, _ = self.check(self.rules([pr()], made=artifacts("coverage-default-1", "airia-ci-fast-path-12345")))
        self.assertEqual(out["tested"], "false")
        self.assertIn("took a fast path", out["reason"])

    def test_an_unreadable_or_cut_status_list_is_not_tested(self):
        for marked in (statuses("a", total=101), {"message": "Not Found"}, {"total_count": 0}, {"statuses": []}):
            with self.subTest(marked=marked):
                out, _, _ = self.check(self.rules([pr()], marked=marked))
                self.assertEqual(out["tested"], "false")
        rules = self.rules([pr()])
        rules.insert(0, (f"commits/{HEAD}/status", {"stderr": "HTTP 502", "exit": 1}))
        out, _, _ = self.check(rules)
        self.assertEqual(out["tested"], "false")
        self.assertIn("could not tell", out["reason"])

    def test_a_full_pull_request_run_with_other_artifacts_is_tested(self):
        out, _, _ = self.check(self.rules([pr()], made=artifacts("coverage-default-1")))
        self.assertEqual(out["tested"], "true")

    def test_a_run_from_before_the_marker_is_not_tested(self):
        out, _, calls = self.check(self.rules([pr()], runs=[run(created="2026-12-19T23:59:59Z")]))
        self.assertEqual(out["tested"], "false")
        self.assertIn("before fast-path runs were marked", out["reason"])
        self.assertFalse([c for c in calls if "artifacts" in c["args"][-1]])

    def test_a_merge_long_after_the_run_is_not_tested_because_the_marker_may_have_expired(self):
        late = [pr(merged="2027-01-20T09:00:00Z")]
        out, _, _ = self.check(self.rules(late))
        self.assertEqual(out["tested"], "false")
        self.assertIn("may have expired", out["reason"])

    def test_the_age_cap_sits_inside_the_legacy_marker_retention(self):
        """The legacy artifact markers were kept 7 days (airia-ci#223). One the store has already deleted would read as
        'no marker': a docs-only run counted as tested."""
        import re
        script = (ROOT / ".github/actions/tree-tested/tree_tested.py").read_text()
        cap = int(re.search(r"MARKER_MAX_AGE = datetime.timedelta\(days=(\d+)\)", script).group(1))
        self.assertLess(cap, 7)

    def test_no_shipped_code_uploads_the_marker_as_an_artifact_any_more(self):
        for path in (".github/workflows/reusable-python-gate.yml", ".github/actions/changes/action.yml"):
            with self.subTest(path=path):
                text = (ROOT / path).read_text()
                self.assertNotIn("upload-artifact", text)
                self.assertIn("airia-ci/fast-path", text)

    def test_a_cut_or_unreadable_artifact_list_is_not_tested(self):
        for made in (artifacts("a", total=101), {"message": "Not Found"}):
            with self.subTest(made=made):
                out, _, _ = self.check(self.rules([pr()], made=made))
                self.assertEqual(out["tested"], "false")
        rules = self.rules([pr()])
        rules.insert(0, ("actions/runs/77/artifacts", {"stderr": "HTTP 502", "exit": 1}))
        self.assertEqual(self.check(rules)[0]["tested"], "false")

    def test_every_other_event_is_not_tested_and_asks_nothing(self):
        for event in ("pull_request", "schedule", "workflow_dispatch", "merge_group"):
            with self.subTest(event=event):
                out, _, calls = self.check(self.rules([pr()]), event=event)
                self.assertEqual(out["tested"], "false")
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
