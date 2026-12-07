# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""scripts/merge_guard.py against a fake `gh`, on responses recorded from real PRs.

What these tests hold: a merge needs the bot's review of the head with no
blocker/major finding, every other finding answered by a person AFTER that
review, and green checks including the Claude review. The fixtures
(tests/fixtures/merge_guard.json) are the GitHub responses of AIRIA-process#1086
(merged 30 s after a review that still listed F1 and F2, whose replies
predated it), AIRIA-process#1094 (a review with no findings) and
Second-Memory-System#240 (merged 11 s after a new minor F2), trimmed to the
fields the guard reads. The recorded PRs are closed; a test opens one by
changing its `state` and `mergeable`.

Run: python3 -m unittest discover -s tests
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import unittest
from unittest import mock

from steps import ROOT, Runner

sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("merge_guard", ROOT / "scripts/merge_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

FIXTURES = json.loads((ROOT / "tests/fixtures/merge_guard.json").read_text())


def opened(name):
    d = copy.deepcopy(FIXTURES[name])
    d["pr"].update(state="open", merged=False, mergeable=True, mergeable_state="clean")
    return d


def person(cid, reply_to, at, login="tumma72", body="Fixed."):
    return {"id": cid, "in_reply_to_id": reply_to, "created_at": at, "user": {"login": login, "type": "User"},
            "body": body, "html_url": f"https://x/pull/7#discussion_r{cid}"}


class MergeGuard(unittest.TestCase):
    def run_guard(self, d, *flags, merge=None):
        rules = [
            [r"pulls/7/reviews", {"json": [d["reviews"]]}],
            [r"pulls/7/comments", {"json": [d["comments"]]}],
            [r"issues/7/comments", {"json": [d["issue_comments"]]}],
            [r"pulls/7/merge", merge or {"json": {"merged": True}}],
            [r"pulls/7$", {"json": [d["pr"]]}],
            [r"/check-runs$", {"json": [{"check_runs": d["check_runs"]}]}],
            [r"/status$", {"json": [{"statuses": d["statuses"]}]}],
        ]
        self.r = Runner(self, rules)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.r.env()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guard.main(["--repo", "o/r", "--pr", "7", *flags])
        return code, out.getvalue(), err.getvalue()

    def reasons(self, out):
        return [line.removeprefix("refused: ") for line in out.splitlines() if line.startswith("refused: ")]

    def test_the_recorded_prs_are_refused_as_closed_pull_requests(self):
        for name in FIXTURES:
            code, out, _ = self.run_guard(FIXTURES[name])
            self.assertEqual(code, 1, name)
            self.assertIn("a: the PR is merged", out)

    # 1086: the replies (14:24) predate the re-review of the new head (14:32) that lists F1 and F2 again.
    def test_a_reply_that_predates_the_re_raise_does_not_count(self):
        code, out, _ = self.run_guard(opened("pr1086"))
        self.assertEqual(code, 1)
        r = self.reasons(out)
        self.assertEqual(len(r), 2, out)
        self.assertTrue(r[0].startswith("e: F1 (minor) has no reply from a person after the latest review"), r)
        self.assertTrue(r[1].startswith("e: F2 (nit)"), r)

    def test_a_review_with_no_findings_on_the_head_with_green_checks_passes(self):
        code, out, _ = self.run_guard(opened("pr1094"))
        self.assertEqual((code, self.reasons(out)), (0, []))
        self.assertIn("ok: o/r#7 passes every rule on e7be9f2", out)

    # 240: F1 and F2 are answered 51 s and 60 s after the review; the guard takes a reply after the review as the
    # answer, as the rule is written. What it cannot judge is whether "accepted as is" is a good one.
    def test_findings_answered_after_the_review_pass(self):
        code, out, _ = self.run_guard(opened("smem240"))
        self.assertEqual((code, self.reasons(out)), (0, []))

    def test_the_same_replies_moved_before_the_review_refuse_it(self):
        d = opened("smem240")
        for c in d["comments"]:
            if c["user"]["type"] == "User":
                c["created_at"] = "2026-12-06T19:21:00Z"
        code, out, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertEqual([x[:2] for x in self.reasons(out)], ["e:", "e:"])

    def test_a_reply_in_another_thread_or_by_a_bot_does_not_answer(self):
        d = opened("smem240")
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        late = "2026-12-06T19:30:00Z"
        d["comments"] += [person(900, 12345, late),
                          person(901, d["comments"][0]["id"], late, login="github-actions[bot]"),
                          {**person(902, d["comments"][1]["id"], late), "user": {"login": "x", "type": "Bot"}}]
        code, out, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.reasons(out)), 2)

    def test_a_resolved_thread_without_a_reply_is_not_an_answer_and_is_never_asked(self):
        d = opened("smem240")
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        code, _, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.r.calls() if "graphql" in c["args"]], "resolution is not read, so it cannot count")

    def test_an_issue_comment_naming_the_id_after_the_review_answers_it(self):
        d = opened("smem240")
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        d["issue_comments"].append({"id": 1, "created_at": "2026-12-06T19:25:00Z", "user": {"login": "tumma72", "type": "User"},
                                    "body": "F1: accepted, the values are read by one tool.\nF2: the pin is local on purpose."})
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, self.reasons(out)), (0, []))
        # ... but not one that came before the review, one that only names F10, or one from the bot.
        d["issue_comments"][-1].update(created_at="2026-12-06T19:00:00Z")
        self.assertEqual(self.run_guard(d)[0], 1)
        d["issue_comments"][-1].update(created_at="2026-12-06T19:25:00Z", body="F10 and F20 are fine")
        self.assertEqual(self.run_guard(d)[0], 1)
        d["issue_comments"][-1].update(body="Re F1 and F2: still unresolved, see above")
        self.assertEqual(self.run_guard(d)[0], 1, "a mention inside a sentence is not an answer")
        d["issue_comments"][-1].update(body="> quoted\n\n**F1** accepted.\n- F2: kept")
        self.assertEqual(self.run_guard(d)[0], 0)
        d["issue_comments"][-1].update(body="F1 F2", user={"login": "github-actions[bot]", "type": "Bot"})
        self.assertEqual(self.run_guard(d)[0], 1)

    def test_a_finding_without_a_comment_link_is_found_by_its_marker(self):
        d = opened("smem240")
        for c in d["issue_comments"]:
            c["body"] = c["body"].replace(" — [comment](", " (not in the diff) [x](")
        self.assertEqual(self.run_guard(d)[0], 0)
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        self.assertEqual(self.run_guard(d)[0], 1)

    def test_a_finding_with_no_comment_at_all_needs_an_issue_comment(self):
        d = opened("smem240")
        d["comments"] = []
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, len(self.reasons(out))), (1, 2))

    def test_a_blocker_major_or_critical_finding_refuses_even_when_answered(self):
        for severity in ("blocker", "major", "critical"):
            d = opened("smem240")
            for c in d["issue_comments"]:
                c["body"] = c["body"].replace("(minor)", f"({severity})")
            code, out, _ = self.run_guard(d)
            self.assertEqual(code, 1, severity)
            self.assertEqual(self.reasons(out), [f"d: the latest review lists F2 ({severity}); a reply is not enough, "
                                                 "the next review must drop it"])

    def test_a_review_of_an_older_head_is_refused(self):
        d = opened("pr1094")
        d["pr"]["head"]["sha"] = "f" * 40
        code, out, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertIn("c: the latest review is of e7be9f2, the head is fffffff", out)

    def test_the_latest_review_is_the_latest_by_time_not_by_position(self):
        d = opened("pr1094")
        d["reviews"].reverse()
        self.assertEqual(self.run_guard(d)[0], 0)

    def test_no_review_by_the_bot_is_refused_and_a_quote_by_a_person_is_not_one(self):
        d = opened("pr1094")
        d["reviews"] = [{**r, "user": {"login": "tumma72", "type": "User"}} for r in d["reviews"]]
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, self.reasons(out)), (1, ["c: the bot has not reviewed this PR"]))

    def test_a_review_without_its_summary_comment_is_refused(self):
        d = opened("pr1094")
        d["issue_comments"] = []
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, self.reasons(out)),
                         (1, ["d: the latest review has no summary comment to read its findings from"]))

    def test_a_draft_or_unmergeable_pr_is_refused(self):
        d = opened("pr1094")
        d["pr"].update(draft=True, mergeable=False, mergeable_state="dirty")
        code, out, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertEqual([x[:2] for x in self.reasons(out)], ["a:", "a:"])
        self.assertIn("a: the PR is a draft", out)
        self.assertIn("mergeable=False, state dirty", out)
        d["pr"].update(draft=False, mergeable=None, mergeable_state="unknown")
        self.assertIn("mergeable=None", self.run_guard(d)[1])

    def test_a_closed_unmerged_pr_is_refused_as_closed(self):
        d = copy.deepcopy(FIXTURES["pr1094"])
        d["pr"]["merged"] = False
        self.assertIn("a: the PR is closed", self.run_guard(d)[1])

    def test_every_check_must_have_finished_green(self):
        for state, conclusion, expected in [("in_progress", None, "b: lint is in_progress"),
                                            ("queued", None, "b: lint is queued"),
                                            ("completed", "failure", "b: lint is failure"),
                                            ("completed", "cancelled", "b: lint is cancelled"),
                                            ("completed", "timed_out", "b: lint is timed_out")]:
            d = opened("pr1094")
            d["check_runs"].append({"name": "lint", "status": state, "conclusion": conclusion})
            code, out, _ = self.run_guard(d)
            self.assertEqual((code, self.reasons(out)), (1, [expected]))

    def test_skipped_and_neutral_checks_pass(self):
        d = opened("pr1094")
        d["check_runs"] += [{"name": "docs", "status": "completed", "conclusion": "skipped"},
                            {"name": "x", "status": "completed", "conclusion": "neutral"}]
        self.assertEqual(self.run_guard(d)[0], 0)

    def test_a_pending_or_failed_status_is_refused(self):
        for state in ("pending", "failure", "error"):
            d = opened("pr1094")
            d["statuses"] = [{"context": "ci/other", "state": state}]
            code, out, _ = self.run_guard(d)
            self.assertEqual((code, self.reasons(out)), (1, [f"b: ci/other is {state}"]))
        d["statuses"] = [{"context": "ci/other", "state": "success"}]
        self.assertEqual(self.run_guard(d)[0], 0)

    def test_the_claude_review_check_must_exist_and_have_succeeded(self):
        d = opened("pr1094")
        d["check_runs"] = [c for c in d["check_runs"] if "claude-review" not in c["name"]]
        self.assertEqual(self.reasons(self.run_guard(d)[1]), ["b: no claude-review check has succeeded on the head"])
        d["check_runs"].append({"name": "Claude Review / claude-review", "status": "completed", "conclusion": "skipped"})
        self.assertEqual(self.reasons(self.run_guard(d)[1]), ["b: no claude-review check has succeeded on the head"])
        d["check_runs"][-1].update(conclusion="failure")
        self.assertEqual(len(self.reasons(self.run_guard(d)[1])), 2)

    def test_a_head_whose_review_was_held_is_refused_on_both_the_check_and_the_missing_review(self):
        # The review job fails when a gate is red (no review of that head). An older head's review does
        # not carry over, and the guard has no allowance for an unreviewed head, round count or not.
        d = opened("pr1094")
        d["pr"]["head"]["sha"] = "f" * 40
        for c in d["check_runs"]:
            if "claude-review" in c["name"]:
                c["conclusion"] = "failure"
        code, out, _ = self.run_guard(d)
        self.assertEqual(code, 1)
        self.assertEqual([x[:2] for x in self.reasons(out)], ["b:", "b:", "c:"])

    def test_a_held_review_that_reads_as_a_pass_is_still_refused_by_rule_c(self):
        # Even a green claude-review check cannot merge a head the bot has not reviewed.
        d = opened("pr1094")
        d["pr"]["head"]["sha"] = "f" * 40
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, [x[:2] for x in self.reasons(out)]), (1, ["c:"]))

    def test_every_reason_is_printed_not_only_the_first(self):
        d = opened("pr1086")
        d["pr"]["draft"] = True
        d["check_runs"].append({"name": "lint", "status": "completed", "conclusion": "failure"})
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, [x[:2] for x in self.reasons(out)]), (1, ["a:", "b:", "e:", "e:"]))

    def test_merge_runs_only_after_every_rule_passes_and_pins_the_head(self):
        code, out, _ = self.run_guard(opened("pr1094"), "--merge")
        self.assertEqual(code, 0)
        self.assertIn("merged o/r#7 (squash) at e7be9f2", out)
        (call,) = [c["args"] for c in self.r.calls() if "pulls/7/merge" in " ".join(c["args"])]
        self.assertEqual(call, ["api", "-X", "PUT", "repos/o/r/pulls/7/merge", "-f", "merge_method=squash",
                                "-f", f"sha={FIXTURES['pr1094']['pr']['head']['sha']}"])
        self.run_guard(opened("pr1094"), "--merge", "--method", "merge")
        self.assertIn("merge_method=merge", self.r.calls()[-1]["args"])

    def test_merge_is_not_called_when_a_rule_fails_and_a_check_alone_never_merges(self):
        code, _, _ = self.run_guard(opened("pr1086"), "--merge")
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.r.calls() if "pulls/7/merge" in " ".join(c["args"])])
        self.run_guard(opened("pr1094"))
        self.assertFalse([c for c in self.r.calls() if "pulls/7/merge" in " ".join(c["args"])])

    def test_a_failed_merge_call_exits_2(self):
        code, out, err = self.run_guard(opened("pr1094"), "--merge", merge={"exit": 1, "stderr": "gh: Base branch was modified (HTTP 409)"})
        self.assertEqual(code, 2)
        self.assertIn("HTTP 409", err)
        self.assertNotIn("merged o/r#7", out)

    def test_a_failed_lookup_exits_2_and_is_never_ok(self):
        r = Runner(self, [[r"pulls/7$", {"exit": 1, "stderr": "HTTP 403"}]])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, r.env()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guard.main(["--repo", "o/r", "--pr", "7", "--merge"])
        self.assertEqual(code, 2)
        self.assertIn("HTTP 403", err.getvalue())
        self.assertNotIn("ok:", out.getvalue())


if __name__ == "__main__":
    unittest.main()
