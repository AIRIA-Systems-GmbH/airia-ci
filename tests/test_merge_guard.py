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


def thread(tid, first_id, resolved=False, marker=True, replies=(), author="Bot"):
    body = "**minor** · F1\n\ntext" + ("\n\n<!-- airia-finding run=5 id=F1 file=a.py -->" if marker else "")
    return {"id": tid, "isResolved": resolved, "comments": {"nodes": [
        {"databaseId": first_id, "body": body, "author": {"__typename": author}},
        *[{"databaseId": first_id + 1 + i, "body": "reply", "author": {"__typename": who}} for i, who in enumerate(replies)]]}}


def thread_page(*nodes):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": list(nodes)}}}}}


F1, F2 = 4818363544, 4818387877  # the finding comments of Second-Memory-System#240


class MergeGuard(unittest.TestCase):
    def run_guard(self, d, *flags, merge=None, threads=None, resolve=None):
        rules = [
            [r"mutation", resolve or {"json": {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}}}],
            [r"graphql", {"json": threads or [thread_page()]}],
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

    def with_runs(self, *runs):
        """The guard on a green PR with extra (name, id, started_at, conclusion) check runs; None = still running."""
        d = opened("pr1094")
        # The recorded runs carry no start, so one of the same name would outrank the ones under test.
        d["check_runs"] = [c for c in d["check_runs"] if c["name"] not in {r[0] for r in runs}]
        d["check_runs"] += [{"name": name, "id": rid, "started_at": at, "conclusion": conclusion,
                             "status": "completed" if conclusion else "in_progress"} for name, rid, at, conclusion in runs]
        code, out, _ = self.run_guard(d)
        return code, self.reasons(out)

    OLD, NEW = "2026-12-07T19:50:00Z", "2026-12-07T20:05:00Z"

    # #205, AIRIA-process#1200: two runs of one workflow on the same head, the first cancelled with a failed job in
    # it, the second green. Listed newest first, so the order of the response decides nothing.
    def test_a_later_green_run_of_the_same_commit_replaces_a_cancelled_and_failed_one(self):
        self.assertEqual(self.with_runs(("changes", 3, self.NEW, "success"), ("daemon-tests", 4, self.NEW, "success"),
                                        ("changes", 1, self.OLD, "cancelled"), ("daemon-tests", 2, self.OLD, "failure")),
                         (0, []))

    def test_a_latest_run_that_is_not_green_is_refused_whatever_ran_before(self):
        for conclusion, state in (("failure", "failure"), ("cancelled", "cancelled"), ("timed_out", "timed_out"),
                                  (None, "in_progress")):
            self.assertEqual(self.with_runs(("lint", 1, self.OLD, "success"), ("lint", 2, self.NEW, conclusion)),
                             (1, [f"b: lint is {state}"]))

    def test_a_check_that_only_the_older_run_has_still_counts(self):
        self.assertEqual(self.with_runs(("e2e", 1, self.OLD, "failure"), ("lint", 2, self.NEW, "success")),
                         (1, ["b: e2e is failure"]))

    def test_runs_started_in_the_same_second_are_ordered_by_id(self):
        self.assertEqual(self.with_runs(("lint", 2, self.NEW, "success"), ("lint", 1, self.NEW, "failure")), (0, []))
        self.assertEqual(self.with_runs(("lint", 2, self.NEW, "failure"), ("lint", 1, self.NEW, "success")),
                         (1, ["b: lint is failure"]))

    def test_a_later_start_wins_over_a_higher_id(self):
        self.assertEqual(self.with_runs(("lint", 9, self.OLD, "success"), ("lint", 1, self.NEW, "failure")),
                         (1, ["b: lint is failure"]))

    def test_a_run_with_no_start_yet_is_the_newest(self):
        self.assertEqual(self.with_runs(("lint", 1, self.NEW, "success"), ("lint", 2, None, None)),
                         (1, ["b: lint is in_progress"]))

    def test_the_same_name_from_another_app_is_another_check(self):
        d = opened("pr1094")
        d["check_runs"] = [c for c in d["check_runs"] if c["name"] != "lint"]
        d["check_runs"] += [{"name": "lint", "id": 1, "app": {"id": 10}, "started_at": self.OLD,
                             "status": "completed", "conclusion": "failure"},
                            {"name": "lint", "id": 2, "app": {"id": 20}, "started_at": self.NEW,
                             "status": "completed", "conclusion": "success"}]
        code, out, _ = self.run_guard(d)
        self.assertEqual((code, self.reasons(out)), (1, ["b: lint is failure"]))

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

    def mutations(self):
        return [c["args"] for c in self.r.calls() if any("resolveReviewThread" in a for a in c["args"])]

    def test_merge_resolves_exactly_the_answered_finding_threads_before_it_merges(self):
        pages = [thread_page(thread("T1", F1), thread("T-person", 7, marker=False)),
                 thread_page(thread("T2", F2), thread("T-done", 8, resolved=True), thread("T-old", 99))]
        code, out, _ = self.run_guard(opened("smem240"), "--merge", threads=pages)
        self.assertEqual(code, 0)
        self.assertEqual([next(a for a in m if a.startswith("thread=")) for m in self.mutations()], ["thread=T1", "thread=T2"])
        order = ["merge" if "pulls/7/merge" in " ".join(c["args"]) else "resolve" if "resolveReviewThread" in " ".join(c["args"]) else ""
                 for c in self.r.calls()]
        self.assertEqual([o for o in order if o], ["resolve", "resolve", "merge"], "all resolved, then merged")
        self.assertIn("resolved the answered finding thread T1", out)

    def test_a_thread_is_left_alone_unless_it_is_a_finding_that_rule_e_accepted(self):
        # T-quote has an accepted comment id but no marker (a person's thread); T-old is a finding the latest review
        # does not list; T-done is already resolved.
        pages = [thread_page(thread("T-quote", F1, marker=False), thread("T-old", 99), thread("T-done", F2, resolved=True))]
        code, _, _ = self.run_guard(opened("smem240"), "--merge", threads=pages)
        self.assertEqual((code, self.mutations()), (0, []))

    def test_a_finding_the_latest_review_dropped_is_resolved_only_with_a_persons_reply_in_its_thread(self):
        # PR #193's own F1: answered, fixed and left out of the next review, so rule e never saw it, yet its open
        # thread blocked the merge.
        pages = [thread_page(thread("T-answered", 100, replies=("User",)), thread("T-bot-only", 200, replies=("Bot",)),
                             thread("T-unanswered", 300), thread("T-person", 400, marker=False, author="User", replies=("User",)),
                             thread("T-quote", 500, author="User", replies=("User",)))]
        code, _, _ = self.run_guard(opened("pr1094"), "--merge", threads=pages)
        self.assertEqual(code, 0)
        self.assertEqual([next(a for a in m if a.startswith("thread=")) for m in self.mutations()], ["thread=T-answered"])

    def test_a_dropped_thread_whose_id_the_latest_review_lists_again_is_left_open(self):
        # Marker id F1 is listed by the latest review of #240 (a different comment): this thread is not shown to be dropped.
        code, _, _ = self.run_guard(opened("smem240"), "--merge", threads=[thread_page(thread("T-same-id", 99, replies=("User",)))])
        self.assertEqual((code, self.mutations()), (0, []))

    def test_nothing_is_resolved_when_a_rule_refuses_or_when_not_merging(self):
        d = opened("smem240")
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        code, _, _ = self.run_guard(d, "--merge", threads=[thread_page(thread("T1", F1))])
        self.assertEqual(code, 1)
        self.assertFalse([c for c in self.r.calls() if "graphql" in c["args"]], "a refused PR touches no thread")
        self.run_guard(opened("smem240"))
        self.assertFalse([c for c in self.r.calls() if "graphql" in c["args"]], "without --merge the guard only reads")

    def test_a_finding_answered_by_an_issue_comment_has_its_thread_resolved_and_an_unlisted_one_not(self):
        d = opened("smem240")
        d["comments"] = [c for c in d["comments"] if c["user"]["type"] == "Bot"]
        d["issue_comments"].append({"id": 1, "created_at": "2026-12-06T19:25:00Z", "user": {"login": "tumma72", "type": "User"},
                                    "body": "F1: ok\nF2: ok"})
        code, _, _ = self.run_guard(d, "--merge", threads=[thread_page(thread("T1", F1), thread("T-old", 99))])
        self.assertEqual((code, len(self.mutations())), (0, 1))

    def test_a_failed_resolve_stops_before_the_merge_and_exits_2(self):
        code, out, err = self.run_guard(opened("smem240"), "--merge", threads=[thread_page(thread("T1", F1))],
                                        resolve={"exit": 1, "stderr": "gh: Resource not accessible (HTTP 403)"})
        self.assertEqual(code, 2)
        self.assertIn("HTTP 403", err)
        self.assertFalse([c for c in self.r.calls() if "pulls/7/merge" in " ".join(c["args"])])
        self.assertNotIn("merged o/r#7", out)

    def test_a_failed_merge_after_resolving_says_the_threads_stay_resolved(self):
        code, _, err = self.run_guard(opened("smem240"), "--merge", threads=[thread_page(thread("T1", F1))],
                                      merge={"exit": 1, "stderr": "gh: Base branch was modified (HTTP 409)"})
        self.assertEqual(code, 2)
        self.assertIn("1 answered finding thread(s) stay resolved", err)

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
