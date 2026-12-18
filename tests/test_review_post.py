# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""The review-post action: the review is one summary comment plus one comment per finding.

- the final message ends with an `airia-findings` block; a missing one fails
  the job, a malformed one is repaired or else fails it only when it names a
  blocking severity, an empty one posts the summary only;
- a finding is an inline comment, a file-level comment when its line is not in
  the diff, and a line of the summary when its file is not in the diff either;
- only the summary carries the footer the once-per-head guard counts;
- a finding already on the PR is linked, not posted again.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import importlib.util
import json
import re
import unittest
import unittest.mock
from pathlib import Path

from steps import ROOT, Runner

ACTION = ROOT / ".github/actions/review-post/action.yml"
SCRIPT = ROOT / ".github/actions/review-post/post_review.py"
spec = importlib.util.spec_from_file_location("post_review", SCRIPT)
pr_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_mod)

FOOTER = "_Automatic review by `claude-code-review.yml`"
HEAD = "c" * 40


def finding(fid="F1", file="src/a.py", line=12, severity="minor", text="`x` is unchecked.", carried=False):
    f = {"id": fid, "file": file, "severity": severity, "text": text, "carried": carried}
    if line is not None:
        f["line"] = line
    return f


def message(findings, summary="## Review\n\nOne thing to fix."):
    return summary + "\n\n```airia-findings\n" + json.dumps({"findings": findings}, indent=1) + "\n```"


def block(body, summary="## Review\n\nNothing blocking."):
    return f"{summary}\n\n```airia-findings\n{body}\n```"


def execution(result: str, **extra) -> list:
    return [{"type": "system"}, {"type": "result", "subtype": "success", "num_turns": 3, "is_error": False,
                                 "permission_denials": [], "result": result, **extra}]


INLINE = r"^api --method POST repos/o/r/pulls/9/comments .* -F line="
FILE_LEVEL = r"^api --method POST repos/o/r/pulls/9/comments .* subject_type=file"
LISTING = r"^api --paginate repos/o/r/pulls/9/comments"
SUMMARY = r"^pr comment 9 "
REVIEWS = r"^api --method POST repos/o/r/pulls/9/reviews "
UNPROCESSABLE = {"exit": 1, "stderr": "gh: Validation Failed (HTTP 422)\npull_request_review_thread.line could not be resolved"}

# What `gh api` really does on a 422: the one-line summary on stderr, the response body (with the errors[]
# detail) on stdout. PR #80's review job showed stderr as exactly `gh: Validation Failed (HTTP 422)`.
NOT_IN_DIFF_422 = {"exit": 1, "stderr": "gh: Validation Failed (HTTP 422)\n",
                   "text": json.dumps({"message": "Validation Failed", "status": "422", "errors": [
                       {"resource": "PullRequestReviewComment", "code": "custom",
                        "field": "pull_request_review_thread.line",
                        "message": "pull_request_review_thread.line could not be resolved"}]})}
OTHER_422 = {"exit": 1, "stderr": "gh: Validation Failed (HTTP 422)\n",
             "text": json.dumps({"message": "Validation Failed", "status": "422", "errors": [
                 {"resource": "PullRequestReviewComment", "code": "custom", "field": "commit_id",
                  "message": "commit_id is not part of the pull request"}]})}


class TheStep(unittest.TestCase):
    """The action's shell and Python together, against a fake `gh`, as the review job runs them."""

    def post(self, msgs, rules=(), version="2.1.300", head=HEAD, run_id="42"):
        rules = [*rules,
                 [LISTING, {"json": []}],
                 [INLINE, {"json": {"html_url": "https://github.com/o/r/pull/9#discussion_r1"}}],
                 [FILE_LEVEL, {"json": {"html_url": "https://github.com/o/r/pull/9#discussion_r2"}}],
                 [r"^api repos/o/r/pulls/9 ", {"json": {"head": {"sha": HEAD}}}],
                 [REVIEWS, {"json": {"id": 7}}],
                 [SUMMARY, {"text": "https://github.com/o/r/pull/9#c1\n"}]]
        r = Runner(self, rules)
        exe = r.tmp / "execution.json"
        if msgs is not None:
            exe.write_text(json.dumps(msgs))
        p = r.run(ACTION, "Post the review", PR="9", RUN_ID=run_id, EXECUTION_FILE=str(exe), CLAUDE_VERSION=version,
                  HEAD_SHA=head, REVIEW_POST_BACKOFF="0,0,0", RUN_URL=f"https://github.com/o/r/actions/runs/{run_id}")
        calls = r.calls()
        summaries = [c["files"]["--body-file"] for c in calls if c["args"][:2] == ["pr", "comment"]]
        findings = [(c["args"], c["files"]) for c in calls if "--method" in c["args"] and "/comments " in c["args"][3] + " "]
        self.reviews = [(c["args"], c["files"]) for c in calls if "--method" in c["args"] and c["args"][3].endswith("/reviews")]
        return p, summaries, findings

    def test_each_finding_is_its_own_inline_comment_and_the_summary_links_them(self):
        both = [finding("F1", "src/a.py", 12), finding("F2", "src/b.py", 3, "minor", "Rename it.")]
        p, summaries, comments = self.post(execution(message(both)))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2, "one comment per finding")
        (args1, files1), (args2, files2) = comments
        self.assertIn("path=src/a.py", args1)
        self.assertIn("line=12", args1)
        self.assertIn("side=RIGHT", args1)
        self.assertIn(f"commit_id={HEAD}", args1)
        self.assertIn("path=src/b.py", args2)
        (body1,) = files1.values()
        self.assertIn("**minor** · F1", body1)
        self.assertIn("`x` is unchecked.", body1)
        (body2,) = files2.values()
        self.assertIn("**minor** · F2", body2)
        (summary,) = summaries
        self.assertIn("- **F1** (minor) `src/a.py:12` — [comment](https://github.com/o/r/pull/9#discussion_r1)", summary)
        self.assertIn("- **F2** (minor) `src/b.py:3`", summary)
        self.assertNotIn("airia-findings", summary, "the machine-readable block is not part of the summary")

    def test_a_review_with_findings_is_a_pr_review_on_the_reviewed_head(self):
        # Without it only the inline comments exist, and a classifier sees no review on a re-reviewed head.
        p, _, _ = self.post(execution(message([finding()])))
        self.assertEqual(p.returncode, 0, p.stderr)
        (args, files), = self.reviews
        self.assertIn(f"commit_id={HEAD}", args)
        self.assertIn("event=COMMENT", args)
        self.assertNotIn("event=APPROVE", args)
        (body,) = files.values()
        self.assertIn("1 finding (F1)", body)
        self.assertNotIn(FOOTER, body, "only the summary comment is counted as a review by the guards")

    def test_a_review_with_no_findings_is_still_a_pr_review_on_the_reviewed_head(self):
        p, summaries, comments = self.post(execution(message([], summary="Nothing blocking.")))
        self.assertEqual((p.returncode, comments, len(summaries)), (0, [], 1))
        (args, files), = self.reviews
        self.assertIn(f"commit_id={HEAD}", args)
        self.assertIn("event=COMMENT", args)
        (body,) = files.values()
        self.assertIn("no findings", body)

    def test_the_review_is_pinned_to_the_prs_head_when_the_caller_passes_none(self):
        other = "d" * 40
        r_rules = [[r"^api repos/o/r/pulls/9 ", {"json": {"head": {"sha": other}}}]]
        p, _, _ = self.post(execution(message([])), rules=r_rules, head="")
        self.assertEqual(p.returncode, 0, p.stderr)
        (args, _), = self.reviews
        self.assertIn(f"commit_id={other}", args)

    def test_a_failing_review_post_fails_the_job_and_leaves_no_summary(self):
        # No summary means a re-run attempt reviews afresh rather than only refreshing a gate table.
        p, summaries, _ = self.post(execution(message([])), rules=[[REVIEWS, {"exit": 1, "stderr": "HTTP 403"}]])
        self.assertEqual((p.returncode, summaries), (1, []))
        self.assertIn("::error title=No review posted::gh api --method failed: HTTP 403", p.stdout)

    def test_a_502_then_success_posts_the_review_once(self):
        # airia-ci#166: GitHub's 5xx on a POST is a retry, not a failed review.
        bad = {"first": 1, "before": {"exit": 1, "stderr": "gh: Server Error (HTTP 502)\n"}, "json": {"id": 7}}
        p, summaries, _ = self.post(execution(message([])), rules=[[REVIEWS, bad]])
        self.assertEqual((p.returncode, len(summaries), len(self.reviews)), (0, 1, 2), p.stdout)
        self.assertNotIn("::error", p.stdout)

    def test_four_500s_fail_the_step_naming_the_call_in_the_log_and_the_summary(self):
        p, summaries, _ = self.post(execution(message([])),
                                    rules=[[REVIEWS, {"exit": 1, "stderr": "gh: Server Error (HTTP 500)\n"}]])
        self.assertEqual((p.returncode, summaries, len(self.reviews)), (1, [], 4))
        named = "POST repos/o/r/pulls/9/reviews failed after 4 attempts, last status HTTP 500"
        self.assertEqual(p.stdout.count("::error"), 1)
        self.assertIn(f"::error title=No review posted::{named}", p.stdout)
        self.assertIn(f"**Review not posted:** {named}", p.stdout)

    def test_a_422_is_not_retried(self):
        p, _, comments = self.post(execution(message([finding()])), rules=[[INLINE, OTHER_422]])
        self.assertEqual((p.returncode, len(comments)), (1, 1))

    def test_a_429_is_retried_and_a_403_is_not(self):
        limited = {"first": 1, "before": {"exit": 1, "stderr": "gh: Too Many Requests (HTTP 429)\n"}, "json": {"id": 7}}
        p, _, _ = self.post(execution(message([])), rules=[[REVIEWS, limited]])
        self.assertEqual((p.returncode, len(self.reviews)), (0, 2), p.stdout)
        p, _, _ = self.post(execution(message([])), rules=[[REVIEWS, {"exit": 1, "stderr": "gh: Forbidden (HTTP 403)\n"}]])
        self.assertEqual((p.returncode, len(self.reviews)), (1, 1))

    def test_an_empty_body_then_success_posts_the_finding_once(self):
        empty = {"first": 1, "before": {"text": ""}, "json": {"html_url": "https://github.com/o/r/pull/9#discussion_r1"}}
        p, summaries, comments = self.post(execution(message([finding()])), rules=[[INLINE, empty]])
        self.assertEqual((p.returncode, len(summaries), len(comments)), (0, 1, 2), p.stdout)
        self.assertIn("[comment](https://github.com/o/r/pull/9#discussion_r1)", summaries[0])

    def test_a_truncated_response_is_retried_and_the_summary_comment_too(self):
        cut = {"first": 2, "before": {"exit": 1, "stderr": "unexpected end of JSON input\n"}, "text": "https://x/c1\n"}
        p, summaries, _ = self.post(execution(message([])), rules=[[SUMMARY, cut]])
        self.assertEqual((p.returncode, len(summaries)), (0, 3), p.stdout)

    def test_the_waits_are_5_15_and_45_seconds_unless_a_test_replaces_them(self):
        self.assertEqual(pr_mod.BACKOFF, (5, 15, 45))
        gone = pr_mod.subprocess.CompletedProcess([], 1, "", "gh: Server Error (HTTP 503)")
        with (unittest.mock.patch.dict("os.environ", clear=False) as env,
              unittest.mock.patch.object(pr_mod, "gh", return_value=gone),
              unittest.mock.patch.object(pr_mod.time, "sleep") as sleep):
            env.pop("REVIEW_POST_BACKOFF", None)
            with self.assertRaises(pr_mod.ReviewError):
                pr_mod.gh_post("POST x", "api")
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5, 15, 45])

    def test_each_finding_comment_names_the_run_and_the_finding_in_a_hidden_marker(self):
        _, _, comments = self.post(execution(message([finding("F7")])), run_id="42")
        (_, files), = comments
        (body,) = files.values()
        self.assertIn("<!-- airia-finding run=42 id=F7 file=src/a.py -->", body)
        self.assertTrue(pr_mod.MARKER.search(body), "the marker is what a re-review and the unanswered-findings check read")

    def test_no_finding_comment_carries_the_review_footer(self):
        # The once-per-head guard counts the footer: a finding comment that had it would count as a review.
        p, summaries, comments = self.post(execution(message([finding("F1"), finding("F2", line=None)])))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2)
        for _, files in comments:
            (body,) = files.values()
            self.assertNotIn(FOOTER, body)
        (summary,) = summaries
        self.assertEqual(summary.count(FOOTER), 1)
        self.assertIn(FOOTER + " — [run log](https://github.com/o/r/actions/runs/42), Claude Code 2.1.300._", summary)
        self.assertTrue(summary.rstrip().endswith("2.1.300._"), "the footer closes the summary")

    def test_a_finding_that_carries_the_footer_in_its_text_is_quoted_without_it_and_fails_the_check(self):
        p, summaries, comments = self.post(execution(message([finding(text=f"copied: {FOOTER} tail")])))
        self.assertEqual((p.returncode, comments), (1, []))
        self.assertIn("would count as a review", p.stdout)
        (summary,) = summaries
        self.assertIn("copied:", summary)
        self.assertIn("tail", summary, "the text still reaches the PR")
        self.assertEqual(summary.count(FOOTER), 1, "only the summary's own footer counts as a review")

    def test_a_line_outside_the_diff_falls_back_to_a_file_level_comment(self):
        p, summaries, comments = self.post(execution(message([finding()])), rules=[[INLINE, UNPROCESSABLE]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2, "the inline attempt, then the file-level one")
        self.assertIn("line=12", comments[0][0])
        self.assertIn("subject_type=file", comments[1][0])
        self.assertNotIn("line=12", comments[1][0])
        self.assertIn("[comment](https://github.com/o/r/pull/9#discussion_r2)", summaries[0])

    def test_a_not_in_the_diff_422_whose_detail_is_only_on_stdout_falls_back_to_a_file_level_comment(self):
        # Real gh keeps the errors[] detail off stderr; matching stderr alone failed every such finding (PR #80).
        p, summaries, comments = self.post(execution(message([finding()])), rules=[[INLINE, NOT_IN_DIFF_422]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2, "the inline attempt, then the file-level one")
        self.assertIn("subject_type=file", comments[1][0])
        self.assertIn("[comment](https://github.com/o/r/pull/9#discussion_r2)", summaries[0])

    def test_a_file_level_422_with_the_detail_on_stdout_falls_back_to_the_summary(self):
        p, summaries, comments = self.post(execution(message([finding()])),
                                           rules=[[INLINE, NOT_IN_DIFF_422], [FILE_LEVEL, NOT_IN_DIFF_422]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2)
        self.assertIn("(not in the diff: answer in a PR comment", summaries[0])

    def test_any_other_422_still_fails_even_with_a_body(self):
        p, summaries, comments = self.post(execution(message([finding()])), rules=[[INLINE, OTHER_422]])
        self.assertEqual((p.returncode, summaries, len(comments)), (1, [], 1))
        self.assertIn("::error title=No review posted::finding F1: gh api failed: gh: Validation Failed (HTTP 422)",
                      p.stdout)

    def test_a_not_in_the_diff_text_without_a_422_status_still_fails(self):
        p, summaries, _ = self.post(execution(message([finding()])), rules=[[INLINE, {
            "exit": 1, "stderr": "gh: Server Error (HTTP 500)\n", "text": NOT_IN_DIFF_422["text"]}]])
        self.assertEqual((p.returncode, summaries), (1, []))

    def test_a_finding_without_a_line_is_file_level_straight_away(self):
        p, _, comments = self.post(execution(message([finding(line=None)])))
        self.assertEqual(p.returncode, 0, p.stderr)
        (args, _), = comments
        self.assertIn("subject_type=file", args)

    def test_a_file_outside_the_diff_has_no_comment_and_stays_in_the_summary(self):
        # No comment can hold a threaded reply here, so the slice-2 check could never see it answered.
        p, summaries, comments = self.post(execution(message([finding(text="No test covers it.\nSecond line.")])),
                                           rules=[[INLINE, UNPROCESSABLE], [FILE_LEVEL, UNPROCESSABLE]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 2, "both attempts failed, and no issue comment follows")
        (summary,) = summaries
        self.assertIn("- **F1** (minor) `src/a.py:12` (not in the diff: answer in a PR comment that quotes its id)", summary)
        self.assertIn("  > No test covers it.\n  > Second line.", summary)
        self.assertNotIn("[comment](", summary)

    def test_an_error_other_than_422_fails_and_posts_no_summary(self):
        p, summaries, _ = self.post(execution(message([finding()])),
                                    rules=[[INLINE, {"exit": 1, "stderr": "HTTP 500: Server Error"}]])
        self.assertEqual((p.returncode, summaries), (1, []))
        self.assertIn("::error title=No review posted::finding F1: gh api failed: HTTP 500", p.stdout)

    def test_a_failing_summary_comment_fails_the_job(self):
        p, _, _ = self.post(execution(message([])), rules=[[SUMMARY, {"exit": 1, "stderr": "HTTP 403"}]])
        self.assertEqual(p.returncode, 1)
        self.assertIn("::error title=No review posted::gh pr comment failed: HTTP 403", p.stdout)

    def test_a_blocker_or_major_finding_fails_the_check_after_the_review_is_posted(self):
        # The required "Claude Review" check is red on a head whose review lists one, so a merge cannot pass it.
        for severity in ("blocker", "major"):
            p, summaries, comments = self.post(execution(message([finding("F1", severity=severity), finding("F2", severity="nit")])))
            self.assertEqual(p.returncode, 1, severity)
            self.assertEqual((len(summaries), len(comments)), (1, 2), "the review is posted in full first")
            self.assertIn(f"::error title=Review lists a blocking finding::the review was posted, and it lists F1 ({severity})", p.stdout)
            self.assertNotIn("F2 (", p.stdout)

    def test_minor_and_nit_findings_leave_the_check_green(self):
        p, _, _ = self.post(execution(message([finding("F1", severity="minor"), finding("F2", severity="nit")])))
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_an_empty_findings_list_posts_the_summary_only(self):
        p, summaries, comments = self.post(execution(message([], summary="Nothing blocking.")))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(comments, [])
        (summary,) = summaries
        self.assertTrue(summary.startswith("Nothing blocking.\n\n---\n" + FOOTER))
        self.assertNotIn("### Findings", summary)

    def test_a_missing_findings_block_posts_the_message_then_fails(self):
        p, summaries, comments = self.post(execution("## Review\n\nLooks right."))
        self.assertEqual((p.returncode, comments), (1, []))
        (summary,) = summaries
        self.assertIn("Looks right.", summary)
        self.assertIn("::error title=Review posted with a malformed findings block::the review was posted, but its "
                      "findings block broke the schema: the final message contains no `airia-findings` block",
                      p.stdout)
        self.assertNotIn("No review posted", p.stdout, "it was posted: the title must not say otherwise")

    def test_a_malformed_findings_block_posts_the_raw_block_then_fails(self):
        bad = ("Review text.\n\n```airia-findings\n{not json, \"severity\": \"major\", "
               "\"text\": \"the lost finding\"\n```")
        p, summaries, comments = self.post(execution(bad))
        self.assertEqual((p.returncode, comments), (1, []))
        (summary,) = summaries
        self.assertIn("Review text.", summary)
        self.assertIn('"text": "the lost finding"', summary, "the raw block reaches the PR")
        self.assertIn("is not JSON of the form", p.stdout)

    def test_a_clean_block_in_the_middle_passes_with_its_trailing_text_and_a_notice(self):
        # Portfolio-Dashboard PR #147: a clean review failed Claude Review because the block was not last.
        mid = message([], summary="## Review\n\nNothing to fix.") + "\n\nSummary table follows: all gates green."
        p, summaries, comments = self.post(execution(mid))
        self.assertEqual((p.returncode, comments), (0, []), p.stdout)
        (summary,) = summaries
        self.assertIn("Nothing to fix.", summary)
        self.assertIn("all gates green.", summary)
        self.assertNotIn("airia-findings", summary)
        self.assertIn("::notice title=Findings block not last::", p.stdout)
        self.assertNotIn("::error", p.stdout)

    def test_a_block_with_findings_in_the_middle_posts_every_finding(self):
        both = [finding("F1", "src/a.py", 12), finding("F2", "src/b.py", 3, "minor", "Rename it.")]
        p, summaries, comments = self.post(execution(message(both) + "\n\nClosing remarks."))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(len(comments), 2)
        self.assertIn("Closing remarks.", summaries[0])
        self.assertIn("::notice title=Findings block not last::", p.stdout)

    def test_a_block_that_is_last_prints_no_notice(self):
        p, _, _ = self.post(execution(message([])))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertNotIn("::notice", p.stdout)

    def test_a_malformed_block_in_the_middle_still_fails(self):
        bad = "Review.\n\n```airia-findings\n{'severity': 'blocker'\n```\n\nTrailing text."
        p, summaries, comments = self.post(execution(bad))
        self.assertEqual((p.returncode, comments), (1, []))
        self.assertIn("Trailing text.", summaries[0])
        self.assertIn("is not JSON of the form", p.stdout)

    # airia-ci#219: a schema slip by the model must not turn a passing review into a failed required check.

    def test_the_219_block_with_python_in_a_value_is_repaired_and_the_finding_posted(self):
        # AIRIA-digital-factory#11, run 50395423292.
        bad = block('{"findings": [\n  {"id": "F1", "file": ". airia/memory/MIL-2.md".replace(" ", ""), "line": 37, '
                    '"severity": "minor", "text": "Hardcoded path.", "carried": false}\n]}')
        p, summaries, comments = self.post(execution(bad))
        self.assertEqual(p.returncode, 0, p.stdout)
        (args, _), = comments
        self.assertIn("path=.airia/memory/MIL-2.md", args)
        (summary,) = summaries
        self.assertIn("### Assumed in the findings block", summary)
        self.assertIn("was not valid JSON and was repaired", summary)
        self.assertNotIn("could not be posted", summary)

    def test_a_repaired_block_with_a_major_finding_still_fails(self):
        bad = block('{"findings": [{"id": "F1", "file": "src/a.py", "severity": "major", "text": "Broken.", '
                    '"carried": false},]}')
        p, summaries, comments = self.post(execution(bad))
        self.assertEqual((p.returncode, len(summaries), len(comments)), (1, 1, 1), p.stdout)
        self.assertIn("::error title=Review lists a blocking finding::", p.stdout)

    def test_an_unreadable_block_with_no_blocking_severity_passes_with_a_warning(self):
        bad = block('{"findings": [{"id": "F1", "severity": "minor", "text": "a "quoted" word, no blocker"}]}',
                    summary="Nothing here blocks the merge; no major issue.")
        p, summaries, comments = self.post(execution(bad))
        self.assertEqual((p.returncode, comments), (0, []), p.stdout)
        self.assertIn("::warning title=Findings block unreadable::", p.stdout)
        self.assertNotIn("::error", p.stdout)
        (summary,) = summaries
        self.assertIn('a "quoted" word, no blocker', summary, "the raw block still reaches the PR")
        self.assertIn("the check passes", summary)
        self.assertNotIn("the check fails", summary)
        (_, files), = self.reviews
        (body,) = files.values()
        self.assertIn("findings block could not be read", body)
        self.assertNotIn("no findings", body)

    def test_an_unreadable_block_naming_a_blocking_severity_fails_in_any_quoting(self):
        for named in ('"severity": "major"', "'severity': 'blocker'", 'severity="Critical"',
                      '\\"severity\\": \\"major\\"', '"severity":\n "blocker".upper()'):
            with self.subTest(named=named):
                p, summaries, _ = self.post(execution(block("{oops " + named)))
                self.assertEqual((p.returncode, len(summaries)), (1, 1), p.stdout)
                self.assertIn("::error title=Review posted with a malformed findings block::", p.stdout)
                self.assertIn("the check fails", summaries[0])

    def test_a_block_of_the_wrong_shape_still_fails(self):
        for wrong in ("[]", '{"findings": {}}', '{"other": 1}'):
            with self.subTest(block=wrong):
                p, _, _ = self.post(execution(block(wrong)))
                self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_carried_that_is_not_a_boolean_still_posts_the_finding_and_names_the_coercion(self):
        # CryptoStudio #472 (run 40706776861): `carried must be true or false` dropped the finding and posted nothing.
        for value in ("yes", 1, None, [], "maybe"):
            with self.subTest(carried=value):
                p, summaries, comments = self.post(execution(message([{**finding(text="Real defect."), "carried": value}])))
                self.assertEqual(p.returncode, 0, p.stderr)
                (_, files), = comments
                self.assertIn("Real defect.", next(iter(files.values())))
                (summary,) = summaries
                self.assertIn("finding F1: carried was", summary)
                self.assertIn("treated as false (a new finding)", summary)

    def test_a_carried_string_is_read_case_insensitively_and_named(self):
        for value, linked in (("TRUE", True), (" False ", False)):
            with self.subTest(carried=value):
                p, summaries, comments = self.post(execution(message([{**finding(), "carried": value}])),
                                                   rules=[[LISTING, {"json": [self.earlier()]}]])
                self.assertEqual((p.returncode, len(comments)), (0, 0 if linked else 1))
                self.assertIn(f"read as {str(linked).lower()}", summaries[0])

    def test_a_missing_carried_is_a_new_finding_and_named(self):
        gone = {k: v for k, v in finding().items() if k != "carried"}
        p, summaries, comments = self.post(execution(message([gone])))
        self.assertEqual((p.returncode, len(comments)), (0, 1))
        self.assertIn("finding F1: carried was missing: treated as false", summaries[0])

    def test_a_finding_failing_another_field_is_quoted_in_the_summary_and_fails_the_check(self):
        both = [finding("F1", severity="huge", text="Lost without the fix."), finding("F2", "src/b.py", 3, text="Fine.")]
        p, summaries, comments = self.post(execution(message(both)))
        self.assertEqual((p.returncode, len(comments)), (1, 1), "the valid finding is still posted as a comment")
        (summary,) = summaries
        self.assertIn("Lost without the fix.", summary)
        self.assertIn("finding F1: severity must be one of", summary)
        self.assertIn("finding F1: severity must be one of", p.stdout)
        self.assertEqual(summary.count(FOOTER), 1)

    def test_a_finding_that_is_not_an_object_is_quoted_raw(self):
        p, summaries, _ = self.post(execution(message(["Plain string finding."])))
        self.assertEqual(p.returncode, 1)
        self.assertIn("Plain string finding.", summaries[0])
        self.assertIn("finding 1: is not an object", summaries[0])

    def test_a_finding_posted_by_an_earlier_review_is_linked_not_posted_again(self):
        # A re-review keeps an open finding's id; its comment is already on the PR.
        p, summaries, comments = self.post(execution(message([finding("F1", carried=True), finding("F2", "src/c.py", 5)])),
                                           rules=[[LISTING, {"json": [self.earlier()]}]])
        self.assertEqual(p.returncode, 0, p.stderr)
        (args, _), = comments
        self.assertIn("path=src/c.py", args, "only the new finding F2 is posted")
        (summary,) = summaries
        self.assertIn("- **F1** (minor) `src/a.py:12` (still open from an earlier review) — "
                      "[comment](https://github.com/o/r/pull/9#discussion_r9)", summary)
        self.assertIn("- **F2** (minor) `src/c.py:5` — [comment]", summary)

    @staticmethod
    def earlier(fid="F1", file="src/a.py", login="github-actions[bot]", kind="Bot"):
        marker = pr_mod.comment_body(finding(fid, file), "41").splitlines()[-1]
        return {"html_url": "https://github.com/o/r/pull/9#discussion_r9", "user": {"login": login, "type": kind},
                "body": f"**minor** · {fid}\n\nOld text.\n\n{marker}\n"}

    def test_a_carried_finding_on_another_file_than_its_marker_is_posted_as_new_and_noted(self):
        # The old F1's comment is about other code: linking it would hide the new problem.
        p, summaries, comments = self.post(execution(message([finding("F1", "src/other.py", 4, carried=True)])),
                                           rules=[[LISTING, {"json": [self.earlier("F1", "src/a.py")]}]])
        self.assertEqual(p.returncode, 0, p.stderr)
        (args, _), = comments
        self.assertIn("path=src/other.py", args)
        self.assertNotIn("still open", summaries[0])
        self.assertNotIn("discussion_r9", summaries[0])
        self.assertIn("marked as carried, but no earlier comment has this id and file: posted as new", summaries[0])

    def test_a_finding_that_is_not_carried_is_posted_as_new_even_on_the_same_id_and_file(self):
        # A fresh review numbers from F1 again, and the model may reuse a file: only `carried` links.
        p, summaries, comments = self.post(execution(message([finding("F1", "src/a.py", 12, carried=False)])),
                                           rules=[[LISTING, {"json": [self.earlier("F1", "src/a.py")]}]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 1)
        self.assertNotIn("discussion_r9", summaries[0])
        self.assertNotIn("still open", summaries[0])
        self.assertNotIn("marked as carried", summaries[0])

    def test_a_carried_finding_with_no_marker_at_all_is_posted_as_new_and_noted(self):
        p, summaries, comments = self.post(execution(message([finding("F9", carried=True)])))
        self.assertEqual((p.returncode, len(comments)), (0, 1))
        self.assertIn("marked as carried", summaries[0])

    def test_the_file_in_the_marker_survives_spaces(self):
        name = "docs/my notes.md"
        self.assertIn("file=docs/my%20notes.md -->", pr_mod.comment_body(finding("F1", name), "42"))
        p, summaries, comments = self.post(execution(message([finding("F1", name, carried=True)])),
                                           rules=[[LISTING, {"json": [self.earlier("F1", name)]}]])
        self.assertEqual((p.returncode, comments), (0, []))
        self.assertIn("still open from an earlier review", summaries[0])

    def test_a_marker_from_another_bot_is_recognised(self):
        app = self.earlier(login="airia-reviewer[bot]")
        p, summaries, comments = self.post(execution(message([finding("F1", carried=True)])),
                                           rules=[[LISTING, {"json": [app]}]])
        self.assertEqual((p.returncode, comments), (0, []))
        self.assertIn("discussion_r9", summaries[0])

    def test_a_marker_quoted_by_a_user_does_not_suppress_a_finding(self):
        spoof = self.earlier(login="a-human", kind="User")
        p, _, comments = self.post(execution(message([finding("F1", carried=True)])),
                                   rules=[[LISTING, {"json": [spoof]}]])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(comments), 1)

    def test_a_422_about_something_else_fails_the_job(self):
        # A push landed mid-review: every comment would 422 on its commit_id, and none may be filed as "not in the diff".
        stale = {"exit": 1, "stderr": "gh: Validation Failed (HTTP 422)\ncommit_id is not part of the pull request"}
        p, summaries, comments = self.post(execution(message([finding()])), rules=[[INLINE, stale]])
        self.assertEqual((p.returncode, summaries, len(comments)), (1, [], 1))
        self.assertIn("::error title=No review posted::finding F1: gh api failed", p.stdout)
        self.assertIn("commit_id is not part of the pull request", p.stdout)

    def test_either_wording_of_the_diff_422_falls_back_case_insensitively(self):
        for wording in ("pull_request_review_thread.line could not be resolved",
                        "Pull request review thread line must be part of the diff"):
            with self.subTest(wording=wording):
                err = {"exit": 1, "stderr": f"gh: Validation Failed (HTTP 422)\n{wording.upper()}"}
                p, _, comments = self.post(execution(message([finding()])), rules=[[INLINE, err]])
                self.assertEqual((p.returncode, len(comments)), (0, 2))

    def test_without_the_event_head_the_prs_head_is_read(self):
        _, _, comments = self.post(execution(message([finding()])), head="")
        self.assertIn(f"commit_id={HEAD}", comments[0][0])

    def test_an_unreadable_head_fails_the_job(self):
        p, summaries, _ = self.post(execution(message([finding()])), head="",
                                    rules=[[r"^api repos/o/r/pulls/9 ", {"exit": 1, "stderr": "HTTP 404"}]])
        self.assertEqual((p.returncode, summaries), (1, []))

    def test_no_version_says_the_action_installed_its_own(self):
        _, summaries, _ = self.post(execution(message([])), version="")
        self.assertIn("Claude Code installed by the action._", summaries[0])

    def test_no_execution_file_fails_and_posts_nothing(self):
        p, summaries, _ = self.post(None)
        self.assertEqual((p.returncode, summaries), (1, []))
        self.assertIn("Claude did not run to completion", p.stdout)
        self.assertIn("::error title=No review posted::", p.stdout)

    def test_an_empty_or_errored_final_message_fails_and_posts_nothing(self):
        for result in (execution("   "), execution("API Error", is_error=True), execution("x")[:1]):
            with self.subTest(result=result[-1]):
                p, summaries, _ = self.post(result)
                self.assertEqual((p.returncode, summaries), (1, []))
                self.assertIn("No review text in the final message.", p.stdout)

    def test_denials_are_listed_first_thing_to_read_when_a_review_is_thin(self):
        denials = [{"tool_name": "Bash", "tool_input": {"command": f"curl {i}"}} for i in range(25)]
        p, _, _ = self.post(execution(message([]), permission_denials=denials))
        self.assertIn("permission denials: 25", p.stdout)
        self.assertIn('- Bash: {"command": "curl 0"}', p.stdout)
        self.assertEqual(p.stdout.count("- Bash:"), 20, "at most twenty are listed")

    def test_the_last_result_message_wins(self):
        msgs = execution("first") + [{"type": "result", "result": message([], summary="second"), "is_error": False}]
        _, summaries, _ = self.post(msgs)
        self.assertTrue(summaries[0].startswith("second\n"))

    def test_a_corrupt_execution_file_is_reported_not_raised(self):
        r = Runner(self)
        exe = r.tmp / "execution.json"
        exe.write_text("{not json")
        p = r.run(ACTION, "Post the review", PR="9", RUN_ID="1", EXECUTION_FILE=str(exe), RUN_URL="u")
        self.assertEqual(p.returncode, 1)
        self.assertIn("No execution file", p.stdout)


def errored(result="", **extra) -> list:
    """A run that ended in an error the way TCC #54's did (run 40724370718): one turn, no model usage, no cost."""
    return execution(result, **{"is_error": True, "num_turns": 1, "total_cost_usd": 0, "modelUsage": {},
                                "duration_ms": 433, **extra})


USED = {"num_turns": 4, "total_cost_usd": 0.12, "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 900}}}
RETRY = "re-run this job after the reset or comment `@claude please review`."


class AUsageLimit(unittest.TestCase):
    """airia-ci#103: a usage limit still fails the check (#54), but the check says it was the limit and when to retry.

    While the account is limited every PR's required `claude-review` is red; a bare "no review posted" sent people
    looking for a broken PR instead of waiting for the reset.
    """

    post = TheStep.post

    def failed(self, msgs):
        p, summaries, _ = self.post(msgs)
        self.assertEqual((p.returncode, summaries, self.reviews), (1, [], []), "fail closed: nothing is posted")
        return p.stdout

    def test_a_limit_text_with_a_reset_time_names_the_limit_and_the_reset(self):
        out = self.failed(errored("You've hit your limit · resets 7pm (Europe/Berlin)"))
        self.assertIn("::error title=Claude usage limit::", out)
        self.assertIn("the limit resets 7pm (Europe/Berlin); " + RETRY, out)
        self.assertNotIn("No review posted", out)

    def test_the_text_after_the_reset_time_never_reaches_the_job_summary(self):
        # airia-ci#113: the job log is public to the repo's readers; only the reset time may leave the execution file.
        out = self.failed(errored("You've hit your limit · resets 7pm (Europe/Berlin) and the account id 4711 is shown"))
        self.assertIn("the limit resets 7pm (Europe/Berlin); " + RETRY, out,
                      "the failure message names the reset time and nothing after it")
        self.assertNotIn("account", out, "the text after the reset time leaked into the public job log")
        self.assertNotIn("4711", out, "the text after the reset time leaked into the public job log")

    def test_the_cli_epoch_form_is_a_reset_time_in_utc(self):
        out = self.failed(errored("Claude AI usage limit reached|1761674400"))
        self.assertIn("::error title=Claude usage limit::", out)
        self.assertIn("the limit resets 2025-10-28 18:00 UTC; " + RETRY, out)

    def test_a_limit_text_without_a_reset_time_still_names_the_limit(self):
        for text in ("Claude usage limit reached. Please try again later.", "5-hour limit reached, resets soon"):
            with self.subTest(text=text):
                out = self.failed(errored(text, **USED))
                self.assertIn("::error title=Claude usage limit::", out)
                self.assertIn("the text gives no reset time; " + RETRY, out)

    def test_an_api_rate_limit_error_in_the_transcript_names_the_limit(self):
        limited = {"type": "assistant", "error": "rate_limit",
                   "message": {"content": [{"type": "text", "text": "API Error: Rate limit reached"}]}}
        out = self.failed([limited, *errored(num_turns=2)])
        self.assertIn("::error title=Claude usage limit::", out)
        self.assertIn(RETRY, out)

    def test_the_limit_text_itself_is_never_printed(self):
        out = self.failed(errored("You've hit your limit · resets 7pm (Europe/Berlin)"))
        self.assertNotIn("hit your limit", out, "stdout is the job summary: only the reset time leaves the file")

    def test_the_zero_usage_signature_is_a_likely_limit_or_auth_failure(self):
        out = self.failed(errored())
        self.assertIn("::error title=Likely Claude usage limit or auth failure::", out)
        self.assertIn("errored after 1 turn with no model usage and no cost", out)
        self.assertIn("(the log does not say which); if it is the limit, " + RETRY, out)

    def test_an_error_after_real_model_usage_stays_no_review_posted(self):
        for extra in (USED, {"num_turns": 0, "total_cost_usd": 0.05, "modelUsage": {"m": {}}}):
            with self.subTest(extra=extra):
                out = self.failed(errored("API Error", **extra))
                self.assertIn("::error title=No review posted::", out)
                self.assertIn("comment `@claude please review` to retry.", out)
                self.assertNotIn("usage limit", out)

    def test_a_limit_that_is_not_a_usage_or_rate_limit_stays_no_review_posted(self):
        # "limit reached" alone is not the account's limit: a context or budget limit is a different failure.
        for text in ("Context limit reached", "Budget limit reached"):
            with self.subTest(text=text):
                out = self.failed(errored(text, **USED))
                self.assertIn("::error title=No review posted::", out)
                self.assertNotIn("usage limit", out)

    # The limit as this repository's own dispatch run met it (2026-11-08): subtype success, is_error unset, one turn,
    # no cost, the limit notice as the result, and a rejected rate_limit_event in the stream.
    NOTICE = "You've hit your weekly limit · resets Nov 11 at 10am (Africa/Johannesburg)"
    TOKEN_OK = "The CLAUDE_CODE_OAUTH_TOKEN authenticated, so this is not a secrets problem."

    @staticmethod
    def event(status, **info):
        return {"type": "rate_limit_event", "rate_limit_info": {"status": status, "rateLimitType": "seven_day", **info}}

    def test_a_success_shaped_limit_notice_is_never_posted_and_names_the_limit(self):
        msgs = execution(self.NOTICE, num_turns=1, total_cost_usd=0)
        del msgs[-1]["is_error"]
        out = self.failed(msgs)
        self.assertIn("::error title=Claude usage limit::", out, "the limit, not a malformed review")
        self.assertIn("the limit resets Nov 11 at 10am (Africa/Johannesburg); " + RETRY + " " + self.TOKEN_OK, out)
        self.assertNotIn("hit your", out, "the notice itself stays out of the public log")
        self.assertNotIn("No review posted", out)

    def test_a_rejected_rate_limit_event_gives_the_reset_as_utc_before_the_text(self):
        msgs = [self.event("rejected", resetsAt=1794384000), *execution("", num_turns=1, total_cost_usd=0)]
        out = self.failed(msgs)
        self.assertIn("::error title=Claude usage limit::", out)
        self.assertIn("the limit resets 2026-11-11 08:00 UTC; " + RETRY + " " + self.TOKEN_OK, out)

    def test_a_rejected_event_without_a_reset_time_still_names_the_limit(self):
        out = self.failed([self.event("rejected"), *errored("")])
        self.assertIn("::error title=Claude usage limit::", out, "the event makes the zero-usage case certain")
        self.assertIn("the text gives no reset time; " + RETRY + " " + self.TOKEN_OK, out)
        self.assertNotIn("auth failure", out)

    def test_an_allowed_event_or_a_waited_out_limit_leaves_a_real_review_posted(self):
        # Every healthy turn emits an `allowed` event with a resetsAt; the retry watchdog emits `rejected` as it starts
        # waiting and the run may then finish. Neither turns a paid-for review into a limit failure.
        for ev in (self.event("allowed", resetsAt=1794441600), self.event("rejected", resetsAt=1794384000)):
            with self.subTest(status=ev["rate_limit_info"]["status"]):
                p, summaries, _ = self.post([ev, *execution(message([]), **USED)])
                self.assertEqual((p.returncode, len(summaries)), (0, 1))
                self.assertNotIn("::error", p.stdout)

    def test_a_paid_run_with_a_rejected_event_and_an_error_is_not_called_a_usage_limit(self):
        # The watchdog emits `rejected`, waits, then the run carries on and fails for another reason. The paid
        # signature (more than one turn, a cost) means the rejection was waited out; the error keeps its own title.
        out = self.failed([self.event("rejected", resetsAt=1794384000), *errored("API Error", **USED)])
        self.assertIn("::error title=No review posted::", out)
        self.assertNotIn("usage limit", out)
        self.assertNotIn(self.TOKEN_OK, out)

    def test_a_paid_run_with_a_rejected_event_and_no_findings_block_is_a_malformed_review(self):
        p, summaries, _ = self.post([self.event("rejected", resetsAt=1794384000),
                                     *execution("## Review\n\nLooks right.", **USED)])
        self.assertEqual((p.returncode, len(summaries)), (1, 1))
        self.assertIn("::error title=Review posted with a malformed findings block::the review was posted, but its "
                      "findings block broke the schema: the final message contains no `airia-findings` block",
                      p.stdout)
        self.assertNotIn("usage limit", p.stdout)
        self.assertNotIn(self.TOKEN_OK, p.stdout)

    def test_a_non_limit_error_is_never_called_a_limit_nor_told_the_token_is_fine(self):
        out = self.failed(errored("API Error", **USED))
        self.assertIn("::error title=No review posted::", out)
        self.assertNotIn("usage limit", out)
        self.assertNotIn(self.TOKEN_OK, out)

    def test_a_normal_review_that_discusses_a_rate_limit_is_posted(self):
        p, summaries, _ = self.post(execution(message([], summary="The 5-hour limit reached check is right.")))
        self.assertEqual((p.returncode, len(summaries)), (0, 1))
        self.assertNotIn("::error", p.stdout)


class ParseFindings(unittest.TestCase):
    def bad(self, findings, expect):
        _, _, _, problems = pr_mod.parse_findings(message(findings))
        self.assertTrue(any(expect in why for why, _ in problems), problems)

    def test_a_valid_block_is_split_from_the_summary(self):
        summary, found, notes, problems = pr_mod.parse_findings(message([finding()], summary="Text."))
        self.assertEqual((summary, found, notes, problems), ("Text.", [finding()], [], []))

    def test_the_last_block_wins_when_the_summary_quotes_one(self):
        quoted = "Format:\n```airia-findings\n{\"findings\": []}\n```\n"
        summary, found, _, _ = pr_mod.parse_findings(message([finding()], summary=quoted))
        self.assertEqual(len(found), 1)
        self.assertIn("Format:", summary)

    def test_text_after_the_block_joins_the_summary_and_the_finding_is_kept(self):
        full = message([finding(text="Kept.")]) + "\n\nAnd one more thing."
        summary, found, _, problems = pr_mod.parse_findings(full)
        self.assertEqual(([f["id"] for f in found], problems), (["F1"], []))
        self.assertIn("And one more thing.", summary)
        self.assertNotIn("airia-findings", summary)

    def test_findings_that_are_not_a_list_or_not_objects_are_problems(self):
        for block in ("{\"findings\": {}}", "[]"):
            _, found, _, problems = pr_mod.parse_findings(f"x\n```airia-findings\n{block}\n```")
            self.assertEqual((found, len(problems)), ([], 1))
            self.assertIn(block, problems[0][1], "the raw block is kept")
        self.bad(["F1"], "finding 1: is not an object")

    def test_a_raw_block_holding_a_fence_and_the_footer_is_quoted_safely(self):
        raw = "x\n```airia-findings\n{oops ```` " + FOOTER + "\n```"
        summary, _, _, problems = pr_mod.parse_findings(raw)
        self.assertNotIn(FOOTER, summary + problems[0][1])
        self.assertIn("`````text", problems[0][1], "the fence outgrows the backticks inside")

    def test_every_field_is_checked(self):
        self.bad([finding(fid="has space")], "no usable id")
        self.bad([finding("F1"), finding("F1")], "the id is used twice")
        self.bad([finding(file=" ")], "has no file")
        self.bad([finding(line=0)], "line must be a positive integer")
        self.bad([finding(line=True)], "line must be a positive integer")
        self.bad([finding(severity="huge")], "severity must be one of")
        self.bad([finding(text="  ")], "has no text")

    def test_repair_drops_trailing_commas_and_applies_string_methods_outside_strings_only(self):
        text = 'Use `"a".replace("a", "b")`, then [1,] and {2,}.'
        raw = ('{"findings": [{"id": "F1", "file": " x-y.py ".strip().replace("-", "_"), "severity": "nit",\n'
               ' "text": ' + json.dumps(text) + ', "carried": false,},],}')
        _, found, notes, problems = pr_mod.parse_findings(block(raw))
        self.assertEqual(([(f["file"], f["text"]) for f in found], len(notes), problems), ([("x_y.py", text)], 1, []))

    def test_an_expression_the_repair_does_not_know_is_not_guessed_at(self):
        for value in ('"a".upper()', '"a" + "b"', '"a".replace(x, "")', '"\\q".strip()'):
            with self.subTest(value=value):
                self.assertIsNone(pr_mod.repair('{"findings": [], "x": ' + value + "}"))

    def test_carried_is_coerced_never_refused(self):
        missing = {k: v for k, v in finding().items() if k != "carried"}
        for given, expect in ((missing, False), ({**finding(), "carried": "true"}, True),
                              ({**finding(), "carried": "No"}, False), ({**finding(), "carried": 1}, False),
                              ({**finding(), "carried": None}, False)):
            _, found, notes, problems = pr_mod.parse_findings(message([given]))
            self.assertEqual(([f["carried"] for f in found], len(notes), problems), ([expect], 1, []), given)
        self.assertEqual(pr_mod.coerce_carried({"carried": True}), (True, None))


class TheShippedFiles(unittest.TestCase):
    def test_the_action_calls_the_script_beside_it(self):
        self.assertRegex(ACTION.read_text(), re.escape('python3 "$GITHUB_ACTION_PATH/post_review.py"'))
        self.assertTrue(Path(SCRIPT).is_file())


if __name__ == "__main__":
    unittest.main()
