# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""The shared review workflow's shipped steps, against a fake `gh`.

- "Skip if this PR already has its automatic review": once per PR, and only a
  re-run attempt of the run that wrote the review asks for a refresh;
- "Post the review": the workflow posts Claude's final message, and a run that
  produced none fails loud instead of going green having posted nothing;
- "Require the merge gate's results": a review that could read no gate job
  fails before Claude runs, instead of going green having verified nothing;
- the credential, git-exclude and staging steps around them.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import re
import subprocess
import unittest

import yaml
from steps import ROOT, Runner, step

WORKFLOW = ROOT / ".github/workflows/reusable-claude-review.yml"
FOOTER = "_Automatic review by `claude-code-review.yml`"


def review(run_id: int, comment_id: int = 7) -> dict:
    body = f"Nothing blocking.\n\n---\n{FOOTER} — [run log](https://github.com/o/r/actions/runs/{run_id}), Claude Code 2.1.288._"
    return {"id": comment_id, "html_url": f"https://github.com/o/r/pull/9#c{comment_id}",
            "user": {"login": "github-actions[bot]"}, "body": body}


class OnceAsksForARefreshOnlyOnARerunOfTheSameRun(unittest.TestCase):
    """Once per head, not once per PR: the check is never green on a head no review covered (airia-ci#60)."""

    HEAD = "b" * 40
    STEP = "Skip if this PR already has its automatic review"

    def once(self, comments, run_id="42", attempt="2", heads=None, head=HEAD, pr_head=None):
        # `heads` maps a review's run id to the PR head that run was for; a missing id is an unreadable run.
        rules = [[r"issues/9/comments", {"json": comments}]]
        for rid, sha in (heads or {}).items():
            rules.append([rf"actions/runs/{rid}( |$)", {"json": {"id": rid, "head_sha": sha}}])
        rules.append([r"actions/runs/\d+( |$)", {"exit": 1, "stderr": "HTTP 404: Not Found"}])
        # `actions/runs/` with no id lists runs, as the real API does: `.head_sha` of the list is null.
        rules.append([r"actions/runs/( |$)", {"json": {"total_count": 0, "workflow_runs": []}}])
        if pr_head:
            rules.append([r"pulls/9( |$)", {"json": {"head": {"sha": pr_head}}}])
        r = Runner(self, rules)
        p = r.run(WORKFLOW, self.STEP, PR="9", RUN_ID=run_id, ATTEMPT=attempt, HEAD_SHA=head)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.stdout = p.stdout + (r.summary.read_text() if r.summary.exists() else "")
        return r.outputs()

    def test_no_prior_review_reviews(self):
        self.assertEqual(self.once([]), {"review": "true"})

    def test_a_rerun_of_the_reviewing_run_refreshes(self):
        self.assertEqual(self.once([review(42)]), {"review": "false", "refresh": "true", "comment-id": "7"})

    def test_a_push_after_the_review_reviews_the_new_head(self):
        # CryptoStudio#430: three commits after the review, and the check passed in 8 s on 250cdad9.
        old = "a" * 40
        expected = {"review": "true", "prior-comment-id": "7", "prior-head": old}
        self.assertEqual(self.once([review(41)], run_id="42", attempt="1", heads={41: old}), expected)
        self.assertEqual(self.once([review(41)], run_id="42", attempt="2", heads={41: old}), expected)

    def test_a_head_already_reviewed_by_another_run_is_skipped(self):
        # ready_for_review or a re-opened PR runs the gate again on the same head.
        self.assertEqual(self.once([review(41)], attempt="1", heads={41: self.HEAD}), {"review": "false"})

    def test_the_newest_review_is_the_one_compared(self):
        old, mid = "a" * 40, "c" * 40
        comments = [review(40, comment_id=5), review(41, comment_id=7)]
        self.assertEqual(self.once(comments, attempt="1", heads={40: old, 41: self.HEAD}), {"review": "false"})
        self.assertEqual(self.once(comments, attempt="1", heads={40: self.HEAD, 41: mid}),
                         {"review": "true", "prior-comment-id": "7", "prior-head": mid})

    def test_a_review_whose_run_cannot_be_read_reviews_again(self):
        # Never green on "could not tell": a deleted or unreadable run counts as another head.
        self.assertEqual(self.once([review(41)], attempt="1"),
                         {"review": "true", "prior-comment-id": "7", "prior-head": "unknown"})

    def test_a_footer_without_its_run_link_reviews_again(self):
        # An edited footer: no run to ask, so the head it covered is unknown, never "null".
        edited = {**review(41), "body": review(41)["body"].replace("/actions/runs/41)", ")")}
        self.assertEqual(self.once([edited], attempt="1", heads={41: self.HEAD}),
                         {"review": "true", "prior-comment-id": "7", "prior-head": "unknown"})

    def test_a_copied_footer_in_the_body_does_not_hide_the_real_run(self):
        # The review body may quote an earlier footer with its run link; the real one comes last.
        quoting = {**review(42), "body": "Quoted: [run log](https://github.com/o/r/actions/runs/41)\n" + review(42)["body"]}
        self.assertEqual(self.once([quoting]), {"review": "false", "refresh": "true", "comment-id": "7"})

    def test_without_the_event_head_the_prs_head_is_read(self):
        self.assertEqual(self.once([review(41)], attempt="1", heads={41: self.HEAD}, head="", pr_head=self.HEAD),
                         {"review": "false"})

    def test_a_run_id_that_is_a_prefix_does_not_match(self):
        self.assertEqual(self.once([review(4200)], run_id="42", heads={4200: self.HEAD}), {"review": "false"})

    def test_many_earlier_reviews_never_stop_a_new_head_being_reviewed(self):
        # No cap (Andrea, 2026-12-07): a fourth, a tenth, any new head gets its review.
        old = "a" * 40
        comments = [review(n, comment_id=n) for n in range(30, 40)]
        heads = {n: old for n in range(30, 40)}
        self.assertEqual(self.once(comments, attempt="1", heads=heads),
                         {"review": "true", "prior-comment-id": "39", "prior-head": old})

    def test_the_head_the_last_review_covered_still_skips_and_its_run_still_refreshes(self):
        comments = [review(n, comment_id=n) for n in (39, 40, 41)]
        heads = {n: "a" * 40 for n in (39, 40)} | {41: self.HEAD}
        self.assertEqual(self.once(comments, attempt="1", heads=heads), {"review": "false"})
        self.assertEqual(self.once(comments, run_id="41", attempt="2", heads=heads),
                         {"review": "false", "refresh": "true", "comment-id": "41"})

    def test_a_dispatched_reviews_marker_counts_for_nothing(self):
        # airia-ci#145 counted these toward the cap; with no cap a marker neither caps nor stands for a review.
        marker = {"id": 90, "author_association": "MEMBER", "html_url": "https://github.com/o/r/pull/9#c90",
                  "user": {"login": "someone"},
                  "body": f"Reviewed.\n<!-- airia-review kind=dispatched head={self.HEAD} -->\n"}
        self.assertEqual(self.once([marker] * 3, attempt="1"), {"review": "true"})

    def test_someone_elses_comment_is_not_a_review(self):
        other = {**review(42), "user": {"login": "a-human"}}
        self.assertEqual(self.once([other]), {"review": "true"})


class HoldTheReviewUntilEveryGateIsGreen(unittest.TestCase):
    """No model call while a gate of the calling run is red or unfinished (Andrea, 2026-12-07).

    "It makes no sense to run a claude review if we already know any of the automated gates
    fails, as we won't be able to merge anyway." A held review FAILS its check: a green one
    would read as a pass on a head no review covered (merge_guard rules b and c refuse it).
    """

    STEP = "Hold the review until every other gate is green"
    OWN = {"name": "claude-review / claude-review", "status": "in_progress", "conclusion": None}

    def hold(self, *jobs, own=OWN, jobs_reply=None):
        listing = {"total_count": len(jobs) + 1, "jobs": [*jobs, own]}
        r = Runner(self, [[r"actions/runs/42/jobs", jobs_reply or {"json": listing}]])
        p = r.run(WORKFLOW, self.STEP, RUN_ID="42")
        self.stdout = p.stdout + (r.summary.read_text() if r.summary.exists() else "")
        return p

    @staticmethod
    def job(name, conclusion="success", status="completed"):
        return {"name": name, "status": status, "conclusion": conclusion}

    def test_every_other_gate_green_lets_the_review_run(self):
        p = self.hold(self.job("unittest"), self.job("lint", "neutral"), self.job("coverage"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Every other gate of run 42 is green", self.stdout)
        self.assertNotIn("::error", self.stdout)

    def test_a_skipped_gate_does_not_hold_the_review(self):
        self.assertEqual(self.hold(self.job("unittest"), self.job("windows", "skipped")).returncode, 0)

    def test_a_failed_gate_holds_the_review_with_an_error_and_a_failing_check(self):
        p = self.hold(self.job("unittest", "failure"), self.job("lint"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("::error title=Review held: a gate is not green::", self.stdout)
        self.assertIn("Not green: unittest (failure).", self.stdout)
        self.assertIn("gh run rerun 42 --failed", self.stdout)

    def test_a_cancelled_or_timed_out_gate_holds_the_review(self):
        for conclusion in ("cancelled", "timed_out", "action_required", "stale", "startup_failure"):
            with self.subTest(conclusion):
                self.assertEqual(self.hold(self.job("unittest", conclusion)).returncode, 1)

    def test_a_gate_still_running_holds_the_review(self):
        p = self.hold(self.job("unittest", None, "in_progress"), self.job("lint", None, "queued"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("Not green: unittest (in_progress), lint (queued).", self.stdout)

    def test_the_review_job_itself_is_not_a_gate_whatever_the_callers_job_is_called(self):
        # `ci / claude-review / claude-review` (the python gate) and a bare `claude-review` are this job.
        for name in ("claude-review", "ci / claude-review / claude-review", "review / claude-review"):
            with self.subTest(name):
                own = {"name": name, "status": "in_progress", "conclusion": None}
                self.assertEqual(self.hold(self.job("gate"), own=own).returncode, 0)

    def test_a_job_that_merely_contains_the_name_is_a_gate(self):
        self.assertEqual(self.hold(self.job("claude-review-docs", "failure")).returncode, 1)

    def test_a_job_list_that_cannot_be_read_holds_the_review(self):
        # Never reviewed on "could not tell".
        p = self.hold(jobs_reply={"exit": 1, "stderr": "HTTP 403"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("::error title=Review held: the run's jobs could not be listed::", self.stdout)

    def test_a_later_all_green_head_is_reviewed(self):
        # The failed head is held; the next push runs the gates green and the review proceeds.
        self.assertEqual(self.hold(self.job("unittest", "failure")).returncode, 1)
        self.assertEqual(self.hold(self.job("unittest")).returncode, 0)

    def test_the_hold_comes_first_and_no_later_step_can_run_after_it_fails(self):
        # Every later step is skipped when the hold fails: any `always()` one also needs the once-step's output.
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["claude-review"]["steps"]
        self.assertEqual(steps[0]["name"], self.STEP)
        self.assertNotIn("continue-on-error", steps[0])
        for st in steps[1:]:
            cond = str(st.get("if", ""))
            if "always()" in cond:
                self.assertRegex(cond, r"steps\.(once|fallback)\.outputs\.", st["name"])


class RequireTheCredential(unittest.TestCase):
    def test_a_missing_token_fails_with_the_fix(self):
        p = Runner(self).run(WORKFLOW, "Require the Claude credential", HAS_CLAUDE_TOKEN="false")
        self.assertEqual(p.returncode, 1)
        self.assertIn("gh secret set CLAUDE_CODE_OAUTH_TOKEN -R o/r", p.stdout)

    def test_a_present_token_passes(self):
        self.assertEqual(Runner(self).run(WORKFLOW, "Require the Claude credential", HAS_CLAUDE_TOKEN="true").returncode, 0)


class RequireTheGateResults(unittest.TestCase):
    """The review exists to verify the gates; one that read none must not be green (airia-ci#24).

    AIRIA-DevTools PR #14 (run 37056603140): ci-results could not list the
    run's jobs, the reviewer said so as told, and Claude Review went green.
    """

    STEP = "Require the merge gate's results"

    def run_with(self, collected, jobs_md="# CI results\n"):
        r = Runner(self)
        (r.tmp / "ci-results").mkdir()
        (r.tmp / "ci-results/jobs.md").write_text(jobs_md)
        return r.run(WORKFLOW, self.STEP, GITHUB_WORKSPACE=str(r.tmp), GITHUB_RUN_ID="37056603140", COLLECTED=collected)

    def test_jobs_that_could_not_be_listed_fail_with_why_and_the_fix(self):
        p = self.run_with("0", "**The run's jobs could not be listed** (gh api exited non-zero)\n")
        self.assertEqual(p.returncode, 1)
        self.assertIn("could not be listed", p.stdout)
        self.assertIn("::error title=No CI results::", p.stdout)
        self.assertIn("gh run rerun 37056603140 --failed", p.stdout)

    def test_a_run_with_no_finished_job_fails(self):
        table = "| Job | Conclusion | Failed steps | Log |\n|---|---|---|---|\n"
        self.assertEqual(self.run_with("0", table).returncode, 1)

    def test_an_unset_count_fails(self):
        # The collect step skipped or never wrote its output: still nothing read.
        self.assertEqual(self.run_with("").returncode, 1)

    def test_a_missing_jobs_md_still_fails_with_the_error(self):
        r = Runner(self)
        p = r.run(WORKFLOW, self.STEP, GITHUB_WORKSPACE=str(r.tmp), GITHUB_RUN_ID="1", COLLECTED="0")
        self.assertEqual(p.returncode, 1)
        self.assertIn("::error title=No CI results::", p.stdout)

    def test_collected_gate_results_pass(self):
        p = self.run_with("3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "")


class StagingForClaude(unittest.TestCase):
    """ci-results/ lives inside the checkout, where Claude can read it, and out of git."""

    def checkout(self, r):
        repo = r.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        return repo

    def test_ci_results_never_shows_in_git_status(self):
        r = Runner(self)
        repo = self.checkout(r)
        self.assertEqual(r.run(WORKFLOW, "Keep ci-results/ out of git", cwd=repo).returncode, 0)
        (repo / "ci-results").mkdir()
        (repo / "ci-results/jobs.md").write_text("x\n")
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual(status, "")

    def test_the_toolchain_status_is_staged_beside_the_gate_results(self):
        r = Runner(self)
        repo = self.checkout(r)
        (r.tmp / "claude-toolchain-status.md").write_text("uv 0.9 provisioned\n")
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((repo / "ci-results/claude-toolchain-status.md").read_text(), "uv 0.9 provisioned\n")

    def test_no_toolchain_status_still_creates_the_directory(self):
        r = Runner(self)
        repo = self.checkout(r)
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([f.name for f in (repo / "ci-results").iterdir()], ["harness.md"])

    def test_the_harness_names_its_commit_and_the_callers_inputs(self):
        # Without it the reviewer of a PR that moves the airia-ci pin cannot
        # tell which harness ran or what the call passed (DevTools PR #20).
        r = Runner(self)
        repo = self.checkout(r)
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo),
                  HARNESS_REF="o/airia-ci/.github/workflows/reusable-claude-review.yml@refs/tags/ci-v3",
                  HARNESS_SHA="ab7b0e6", CALLER_INPUTS='{"pr-number": 20}')
        self.assertEqual(p.returncode, 0, p.stderr)
        harness = (repo / "ci-results/harness.md").read_text()
        self.assertIn("reusable-claude-review.yml@refs/tags/ci-v3", harness)
        self.assertIn("- Commit: ab7b0e6", harness)
        self.assertIn('{"pr-number": 20}', harness)

    def test_a_re_review_gets_the_earlier_review_as_its_memory(self):
        # A stateless re-roll on every push is the ping-pong of AIRIA-framework #405; with the
        # earlier review in hand, the next one reports only what is new or still open.
        r = Runner(self, [[r"issues/comments/7( |$)", {"json": review(41)}]])
        repo = self.checkout(r)
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo),
                  PRIOR_COMMENT_ID="7", PRIOR_HEAD="a" * 40)
        self.assertEqual(p.returncode, 0, p.stderr)
        prior = (repo / "ci-results/previous-review.md").read_text()
        self.assertTrue(prior.startswith(f"# The earlier automatic review, of head {'a' * 40}\n"), prior)
        self.assertIn("Nothing blocking.", prior)
        self.assertNotIn(FOOTER, prior, "a reviewer shown the footer copies it into its own body")
        self.assertIn("ci-results/previous-review.md", WORKFLOW.read_text(), "the prompt points the reviewer at it")

    def test_an_unreadable_earlier_review_still_lets_the_review_run(self):
        r = Runner(self, [[r"issues/comments/7( |$)", {"exit": 1, "stderr": "HTTP 404"}]])
        repo = self.checkout(r)
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo),
                  PRIOR_COMMENT_ID="7", PRIOR_HEAD="unknown")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse((repo / "ci-results/previous-review.md").exists())

    def test_a_runner_without_the_job_workflow_context_says_unknown(self):
        r = Runner(self)
        repo = self.checkout(r)
        p = r.run(WORKFLOW, "Stage the toolchain status for Claude", cwd=repo, GITHUB_WORKSPACE=str(repo),
                  HARNESS_REF="", HARNESS_SHA="", CALLER_INPUTS="{}")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("- Commit: unknown", (repo / "ci-results/harness.md").read_text())


class InternalPins(unittest.TestCase):
    """Consumers call @main, so airia-ci calls itself @main: one @ci-vN ref and an @main caller runs a mixed gate."""

    def test_every_ref_to_airia_ci_under_github_is_main(self):
        refs = {f"{f.relative_to(ROOT)}: {m.group(0)}"
                for f in sorted((ROOT / ".github").rglob("*.yml"))
                for m in re.finditer(r"AIRIA-Systems-GmbH/airia-ci/\S+@\S+", f.read_text())}
        self.assertTrue(refs, "the reusable workflows call their actions by full path")
        self.assertEqual({r for r in refs if not r.endswith("@main")}, set())

    def test_init_wires_a_new_consumer_to_main(self):
        # A consumer wired to a frozen tag would never receive a fix.
        (tag,) = re.findall(r'^TAG = "(.+)"$', (ROOT / "scripts/init.py").read_text(), re.MULTILINE)
        self.assertEqual(tag, "main")


class PostTheReview(unittest.TestCase):
    """The workflow posts, not the model: the review-post action does it (its cases are in test_review_post.py)."""

    def test_the_step_calls_the_action_at_main_and_passes_what_it_needs(self):
        s = step(WORKFLOW, "Post the review")
        self.assertEqual(s["uses"], "AIRIA-Systems-GmbH/airia-ci/.github/actions/review-post@main")
        self.assertNotIn("run", s, "the posting is the action's post_review.py, not an inline block")
        self.assertEqual(set(s["with"]), {"pr", "execution-file", "run-id", "run-url", "claude-version", "head-sha",
                                          "github-token"})
        self.assertIn("steps.claude-review.outputs.execution_file", s["with"]["execution-file"])

    def test_the_step_still_runs_when_claude_failed_but_not_when_it_was_skipped(self):
        # Green means posted: a failed Claude step still reaches the step that fails loud with no review.
        cond = step(WORKFLOW, "Post the review")["if"]
        self.assertIn("always()", cond)
        self.assertIn("steps.claude-review.outcome != 'skipped'", cond)

    def test_the_prompt_asks_for_the_findings_block_and_the_carried_flag(self):
        # The prompt is the job's REVIEW_PROMPT env, which both Claude runs read (airia-ci#139).
        prompt = yaml.safe_load(WORKFLOW.read_text())["jobs"]["claude-review"]["env"]["REVIEW_PROMPT"]
        for fragment in ("```airia-findings", '{"findings": []}', "blocker", '"carried": true', '"carried": false',
                         "ci-results/previous-review.md"):
            self.assertIn(fragment, prompt)
        self.assertEqual(step(WORKFLOW, "Run Claude Code Review")["with"]["prompt"], "${{ env.REVIEW_PROMPT }}")


if __name__ == "__main__":
    unittest.main()
