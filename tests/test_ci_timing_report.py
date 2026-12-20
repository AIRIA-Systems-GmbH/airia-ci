# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""runners/ci-timing-report.py: the weekly CI timing report.

What these tests hold, and why it matters: the report decides which CI work gets fixed, so a number
must never come from a partial listing (a truncated listing and a gh error fail loudly); the shared
API budget is spent once (a cache hit makes no call; a settled day is listed once; the budget floors
stop the run); the definitions are the ones the report prints (queue vs execution, PR CI time with
and without the review job, only all-success heads, skipped jobs and the responder in no figure,
host slowdown, the headline on the slowest host); and the trend is computed from the previous week.

The API is a fake `fetch` serving tests/fixtures/ci_timing (made-up repos and runner names).

Run: python3 -m unittest tests.test_ci_timing_report
"""

from __future__ import annotations

import datetime
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests/fixtures/ci_timing"
HOSTS = "alpha=host-a beta=host-b"
REPO = "example-org/widgets"
IDLE = "example-org/idle"
TODAY = datetime.date(2026, 12, 11)
END = datetime.date(2026, 12, 10)

spec = importlib.util.spec_from_file_location("ci_timing_report", ROOT / "runners/ci-timing-report.py")
ctr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctr)


def load(name):
    return json.loads((FIXTURES / name).read_text())


class FakeApi:
    """A fake `gh api`: the fixture runs and jobs behind the same paths and paging the real API has."""

    def __init__(self, remaining=5000, page_cap=100, runs=None, drop_last=False, rate_after=None, pushes=None,
                 pulls=None, git=None, pr_runs=None, runners=None, repo_runners=None):
        self.runs = runs if runs is not None else load("runs.json")
        self.pushes = pushes or {}  # repo -> push-to-main runs
        merged = {"state": "closed", "merged_at": "2026-12-09T00:00:00Z"}
        # pull number -> pulls/<n> answer (#9 was closed unmerged); a commit's PRs are under "commit:<sha>"
        self.pulls = {7: merged, 8: merged, 5: merged, 9: {"state": "closed", "merged_at": None}, **(pulls or {})}
        self.git = git or {}  # sha -> tree sha
        self.pr_runs = pr_runs or {}  # (workflow file, head sha) -> successful pull_request runs
        self.runners = runners  # None: the org runner list is refused (403)
        self.repo_runners = repo_runners or {}  # the pool is registered per repository: repo -> runners
        self.jobs = load("jobs.json")
        self.remaining = remaining
        self.rate_after = rate_after  # (calls, remaining): the budget other lanes leave after N calls
        self.page_cap = page_cap
        self.drop_last = drop_last
        self.paths = []

    def __call__(self, path):
        if path == "rate_limit":
            if self.rate_after and len(self.paths) >= self.rate_after[0]:
                return {"resources": {"core": {"remaining": self.rate_after[1]}}}
            return {"resources": {"core": {"remaining": self.remaining}}}
        self.paths.append(path)
        url = urlparse(path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.split("/")
        if parts[0] == "orgs" and parts[-1] == "runners":
            if self.runners is None:
                raise ctr.Fatal("gh api orgs/example-org/actions/runners failed (1): HTTP 403")
            return self.page(q, "runners", self.runners)
        if parts[0] == "repos" and parts[-1] == "runners":
            return self.page(q, "runners", self.repo_runners.get("/".join(parts[1:3]), []))
        if parts[0] == "orgs":
            return [{"full_name": r, "archived": False} for r in self.runs] + [{"full_name": "example-org/old", "archived": True}]
        repo = "/".join(parts[1:3])
        if parts[3] == "pulls":
            return self.pulls[int(parts[4])]
        if parts[3] == "commits" and parts[-1] == "status":
            return {"total_count": 0, "statuses": []}
        if parts[3] == "commits":
            if f"commit:{parts[4]}" not in self.pulls:
                raise ctr.Fatal(f"gh api {path} failed (1): HTTP 502")
            return self.pulls[f"commit:{parts[4]}"]
        if parts[3] == "git":
            if parts[5] not in self.git:
                raise ctr.Fatal(f"gh api {path} failed (1): HTTP 404")
            return {"tree": {"sha": self.git[parts[5]]}}
        if parts[3:5] == ["actions", "workflows"]:
            runs = self.pr_runs.get((parts[5], q["head_sha"]), [])
            return {"total_count": len(runs), "workflow_runs": runs}
        if parts[-1] == "artifacts":
            return {"total_count": 0, "artifacts": []}
        if parts[-1] == "jobs":
            run_id = parts[5]
            self_jobs = self.jobs[run_id]
            return self.page(q, "jobs", self_jobs)
        source = self.pushes.get(repo, []) if q.get("event") == "push" else self.runs[repo]
        runs = [r for r in source if self.match(r["created_at"], q["created"])]
        return self.page(q, "workflow_runs", runs)

    @staticmethod
    def match(created, spec):
        if spec.startswith(">="):
            return created[:10] >= spec[2:]
        if ".." in spec:
            lo, hi = spec.split("..")
            return lo <= created <= hi
        return created[:10] == spec

    def page(self, q, key, items):
        size = min(int(q.get("per_page", 30)), self.page_cap)
        page = int(q.get("page", 1))
        got = items[(page - 1) * size : page * size]
        if self.drop_last and got and page * size >= len(items):
            got = got[:-1]
        return {"total_count": len(items), key: got}

    def calls_to(self, needle):
        return [p for p in self.paths if needle in p]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = ctr.Cache(os.path.join(self.tmp.name, "cache"))
        self.state = os.path.join(self.tmp.name, "state")
        self.hosts = ctr.parse_hosts(HOSTS)

    def report(self, api=None, repos=(REPO, IDLE)):
        api = api or FakeApi()
        client = ctr.Client(api)
        client.start()
        rep = ctr.build_report(client, self.cache, self.state, list(repos), self.hosts, END, 7, TODAY)
        return rep, api, client


class Collection(Base):
    def test_truncated_listing_fails_loudly(self):
        """A listing that returns fewer runs than total_count would understate the week: refuse it."""
        with self.assertRaisesRegex(ctr.Fatal, "fetched .* but total_count is"):
            self.report(FakeApi(drop_last=True))

    def test_listing_is_paged_to_total_count(self):
        rep, api, _ = self.report(FakeApi(page_cap=1))
        self.assertEqual(rep["metrics"]["runs_success_n"], 3)
        self.assertTrue(any("page=2" in p for p in api.calls_to("created=2026-12-08")))

    def test_gh_error_fails_loudly_with_command_and_stderr(self):
        done = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="HTTP 502 bad gateway")
        with mock.patch.object(subprocess, "run", return_value=done), self.assertRaises(ctr.Fatal) as cm:
            ctr.gh_fetch("repos/x/y/actions/runs")
        self.assertIn("gh api repos/x/y/actions/runs", str(cm.exception))
        self.assertIn("HTTP 502 bad gateway", str(cm.exception))

    def test_json_error_fails_loudly(self):
        done = subprocess.CompletedProcess(["gh"], 0, stdout="<html>", stderr="")
        with mock.patch.object(subprocess, "run", return_value=done), self.assertRaisesRegex(ctr.Fatal, "invalid JSON"):
            ctr.gh_fetch("repos/x/y/actions/runs")

    def test_main_exits_non_zero_on_gh_error(self):
        def broken(path):
            if path == "rate_limit":
                return {"resources": {"core": {"remaining": 5000}}}
            raise ctr.Fatal(f"gh api {path} failed (1): boom")

        env = {"CI_TIMING_CACHE": self.cache.root, "CI_TIMING_STATE": self.state, "CI_RUNNER_HOSTS": HOSTS}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(ctr, "utc_today", return_value=TODAY),
            self.assertRaises(SystemExit) as cm,
        ):
            ctr.main(["--end", "2026-12-10", "--repos", REPO], fetch=broken)
        self.assertIn("boom", str(cm.exception))

    def test_a_day_over_the_query_limit_is_split_into_hours(self):
        with mock.patch.object(ctr, "MAX_QUERY", 3):
            runs = ctr.fetch_day(ctr.Client(FakeApi()), REPO, datetime.date(2026, 12, 8))
        self.assertEqual(len(runs), 6)  # all six runs of the day, equal to the day's total_count
        api = FakeApi()
        with mock.patch.object(ctr, "MAX_QUERY", 3):
            ctr.fetch_day(ctr.Client(api), REPO, datetime.date(2026, 12, 8))
        self.assertEqual(len(api.calls_to("T10:00:00Z..")) + len(api.calls_to("T11:00:00Z..")), 2)

    def test_a_cache_hit_makes_no_call(self):
        self.report()
        api = FakeApi()
        self.report(api)
        self.assertEqual(api.calls_to("/jobs"), [], "a completed run's jobs never change: no second call")
        self.assertEqual(api.calls_to("created=2026-12-08"), [], "a day older than 2 days is listed once")
        self.assertTrue(api.calls_to("created=2026-12-09"), "yesterday may still change: listed again")

    def test_a_day_inside_the_last_two_days_is_not_cached(self):
        self.report()
        self.assertFalse(self.cache.has(ctr.day_rel(REPO, datetime.date(2026, 12, 9))))
        self.assertTrue(self.cache.has(ctr.day_rel(REPO, datetime.date(2026, 12, 8))))

    def test_responder_and_skipped_runs_cost_no_jobs_call(self):
        _, api, _ = self.report()
        fetched = {p.split("/")[5] for p in api.calls_to("/jobs")}
        self.assertEqual(fetched, {"1", "2", "3", "4", "5"})  # not 6 (Claude Code), not 7 (skipped)

    def test_a_repository_without_runs_costs_one_call_and_is_skipped(self):
        rep, api, _ = self.report()
        self.assertEqual(rep["skipped_repos"], [IDLE])
        self.assertEqual(len(api.calls_to(IDLE)), 1)

    def test_corrupt_cache_is_an_error_not_a_miss(self):
        self.cache.write("jobs/x.json", {})
        with open(self.cache.path("jobs/x.json"), "w") as f:
            f.write("{")
        with self.assertRaisesRegex(ctr.Fatal, "corrupt cache"):
            self.cache.read("jobs/x.json")


class Budget(Base):
    def test_refuses_to_start_below_the_floor(self):
        with self.assertRaisesRegex(ctr.BudgetStop, "refusing to start"):
            ctr.Client(FakeApi(remaining=1499)).start()

    def test_stops_cleanly_below_500_and_keeps_the_cache(self):
        api = FakeApi(rate_after=(3, 400))
        client = ctr.Client(api, resync=2)
        client.start()
        with self.assertRaisesRegex(ctr.BudgetStop, "run again later"):
            ctr.collect(client, self.cache, [REPO], ctr.window_days(END, 7), [], TODAY, jobs_workers=1)
        self.assertTrue(self.cache.has(ctr.day_rel(REPO, datetime.date(2026, 12, 4))))

    def test_dry_run_prints_cost_from_the_cache_state(self):
        env = {"CI_TIMING_CACHE": self.cache.root, "CI_TIMING_STATE": self.state}
        args = ["--dry-run-budget", "--end", "2026-12-10", "--repos", REPO]

        def run():
            out = io.StringIO()
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(ctr, "utc_today", return_value=TODAY),
                redirect_stdout(out),
            ):
                self.assertEqual(ctr.main(args, fetch=FakeApi()), 0)
            return out.getvalue()

        cold = run()
        self.report()
        warm = run()
        self.assertIn("7 uncached days", cold)
        self.assertIn("2 uncached days", warm)  # only yesterday and today stay uncached
        self.assertIn("0 jobs calls known", warm)
        self.assertIn("API calls left: 5000", warm)


class Definitions(Base):
    def setUp(self):
        super().setUp()
        self.rep, self.api, _ = self.report()

    def head(self, sha):
        return next(h for h in self.rep["heads"] if h["head"] == sha[:10])

    def test_queue_wait_and_execution_are_split_per_job(self):
        top = {(r["workflow"], r["job"]): r for r in self.rep["top_jobs_by_total_minutes"]}
        lint = top[("CI", "lint")]  # run 1: queued 60 s, ran 120 s; run 3: queued 10 s, ran 90 s
        self.assertEqual(lint["n"], 2)
        self.assertAlmostEqual(lint["queue"]["median"], (1.0 + 10 / 60) / 2)
        self.assertAlmostEqual(lint["exec"]["median"], (2.0 + 1.5) / 2)
        self.assertAlmostEqual(lint["total_minutes"], 3.5)

    def test_pr_ci_time_with_and_without_the_review_job(self):
        a = self.head("a" * 12)  # created 10:00:00; review ends 10:20:00, last other job 10:15:40
        self.assertAlmostEqual(a["with_review"], 20.0)
        self.assertAlmostEqual(a["without_review"], 15 + 40 / 60)

    def test_only_all_success_heads_count(self):
        shas = {h["head"] for h in self.rep["heads"]}
        self.assertEqual(shas, {"a" * 10, "b" * 10})  # c failed, d was cancelled, f was skipped
        self.assertEqual(self.rep["metrics"]["heads_n"], 2)

    def test_failed_and_superseded_runs_are_counted_apart_with_their_minutes(self):
        by_kind = {b["kind"]: b for b in self.rep["not_successful"]}
        self.assertEqual(by_kind["failed"]["runs"], 1)
        self.assertAlmostEqual(by_kind["failed"]["minutes"], 5.0)
        self.assertEqual(by_kind["superseded"]["runs"], 1)  # cancelled, a later run of the branch exists
        self.assertAlmostEqual(by_kind["superseded"]["minutes"], 55 / 60)
        self.assertNotIn("cancelled", by_kind)

    def test_skipped_jobs_and_the_responder_are_in_no_statistic(self):
        jobs = {r["job"] for r in self.rep["top_jobs_by_total_minutes"]}
        self.assertNotIn("deploy", jobs)
        self.assertEqual(self.rep["hosts"]["host-a"]["jobs"] + self.rep["hosts"]["host-b"]["jobs"], 6)
        self.assertEqual(self.rep["metrics"]["runs_success_n"], 3)  # run 6 (Claude Code) is not a run of the PR

    def test_run_duration_uses_run_started_at_to_updated_at(self):
        self.assertAlmostEqual(self.rep["metrics"]["run_duration_median"], 15 + 10 / 60)

    def test_the_chain_ends_in_the_last_non_review_job_and_names_the_host(self):
        self.assertEqual(self.head("a" * 12)["host"], "host-b")
        self.assertEqual(self.head("b" * 12)["host"], "host-a")
        crit = {r["job"]: r for r in self.rep["top_jobs_on_critical_path"]}
        self.assertEqual(crit["test"]["critical_in_heads"], 2)

    def test_host_slowdown_is_the_ratio_to_the_fastest_hosts_median(self):
        # CI/test ran 15 min on host-b (beta-1) and 10 min on host-a (alpha-2)
        self.assertAlmostEqual(self.rep["hosts"]["host-b"]["slowdown_median"], 1.5)
        self.assertAlmostEqual(self.rep["hosts"]["host-a"]["slowdown_median"], 1.0)
        self.assertEqual(self.rep["hosts"]["host-b"]["slowdown_n"], 1)

    def test_headline_is_on_the_slowest_host_and_all_heads_is_reported_too(self):
        h = self.rep["headline"]
        self.assertEqual(h["host"], "host-b")
        self.assertEqual(h["slowest_host"]["n"], 1)
        self.assertAlmostEqual(h["slowest_host"]["median"], 15 + 40 / 60)
        self.assertEqual(h["all_heads"]["n"], 2)
        self.assertAlmostEqual(h["all_heads"]["median"], (15 + 40 / 60 + 10 + 40 / 60) / 2)

    def test_steps_are_ranked_by_total_minutes(self):
        top = self.rep["top_steps_by_total_minutes"][0]
        self.assertEqual((top["job"], top["step"]), ("test", "Run tests"))
        self.assertEqual(top["n"], 2)

    def test_the_report_text_starts_with_the_definitions(self):
        md = ctr.render(self.rep)
        self.assertLess(md.index("## Definitions"), md.index("## Headline"))
        self.assertIn("queue wait of a job = started_at - created_at", md)


class CriticalPath(unittest.TestCase):
    """The head's critical path follows `needs:`: a long shard an aggregator waited on is the bottleneck."""

    def job(self, name, runner, created, started, completed):
        return {
            "name": name, "conclusion": "success", "runner_name": runner, "steps": [],
            "created_at": f"2026-12-10T{created}Z", "started_at": f"2026-12-10T{started}Z",
            "completed_at": f"2026-12-10T{completed}Z",
        }

    def analyse(self, jobs):
        run = {
            "id": 1, "name": "CI", "status": "completed", "conclusion": "success", "head_sha": "c" * 40,
            "head_branch": "x", "created_at": "2026-12-10T10:00:00Z", "run_started_at": "2026-12-10T10:00:00Z",
            "updated_at": "2026-12-10T10:30:00Z", "jobs": jobs,
        }
        return ctr.analyse({REPO: {"runs": [run]}}, ctr.parse_hosts(HOSTS))

    def fixture(self):
        return [
            self.job("lint", "alpha-1", "10:00:00", "10:00:05", "10:01:00"),
            self.job("shard", "beta-1", "10:00:00", "10:00:10", "10:20:00"),
            self.job("tests", "alpha-2", "10:20:00", "10:20:05", "10:20:30"),
            self.job("coverage", "alpha-2", "10:20:30", "10:20:35", "10:23:30"),
            self.job("claude-review", "alpha-3", "10:23:30", "10:23:35", "10:28:00"),
        ]

    def test_the_long_shard_the_aggregators_waited_on_is_on_the_chain_and_ranks_first(self):
        rep = self.analyse(self.fixture())
        chain = rep["heads"][0]["chain"]
        self.assertEqual([c["job"] for c in chain], ["shard", "tests", "coverage"])
        top = rep["top_jobs_on_critical_path"]
        self.assertEqual(top[0]["job"], "shard")
        self.assertAlmostEqual(top[0]["critical_minutes"], 19 + 50 / 60)
        self.assertEqual(top[0]["critical_in_heads"], 1)
        self.assertNotIn("lint", [r["job"] for r in top])  # finished early, nothing waited on it
        self.assertNotIn("claude-review", [r["job"] for r in top])

    def test_the_heads_host_is_the_long_shards_not_the_aggregators(self):
        rep = self.analyse(self.fixture())
        self.assertEqual(rep["heads"][0]["host"], "host-b")  # coverage, the last job, ran on host-a
        self.assertEqual(rep["heads"][0]["chain"][0]["host"], "host-b")

    def test_a_job_created_at_the_runs_start_has_no_predecessor(self):
        jobs = [
            self.job("a", "alpha-1", "10:00:00", "10:00:05", "10:05:00"),
            self.job("b", "alpha-1", "10:00:00", "10:05:10", "10:10:00"),  # queued for a runner, not waiting on a
        ]
        chain = self.analyse(jobs)["heads"][0]["chain"]
        self.assertEqual([c["job"] for c in chain], ["b"])
        self.assertAlmostEqual(chain[0]["queue"], 5 + 10 / 60)

    def test_a_job_created_exactly_when_another_completed_waited_on_it(self):
        jobs = [
            self.job("a", "alpha-1", "10:00:00", "10:00:05", "10:05:00"),
            self.job("b", "alpha-1", "10:05:00", "10:05:05", "10:06:00"),
        ]
        self.assertEqual([c["job"] for c in self.analyse(jobs)["heads"][0]["chain"]], ["a", "b"])

    def test_jobs_completing_in_the_same_second_as_the_next_is_created_end_the_chain_without_repeats(self):
        # p and x are instant jobs created and completed at the second z is created: each was the other's
        # predecessor, so the walk bounced between them forever before a job on the chain was excluded.
        jobs = [
            self.job("first", "alpha-1", "10:00:00", "10:00:05", "10:05:00"),
            self.job("p", "alpha-1", "10:05:00", "10:05:00", "10:05:00"),
            self.job("x", "alpha-1", "10:05:00", "10:05:00", "10:05:00"),
            self.job("z", "alpha-1", "10:05:00", "10:05:01", "10:06:00"),
        ]
        run = {"jobs": jobs}
        chain = ctr.critical_chain(run, jobs[3])
        self.assertEqual(len(chain), len({id(j) for j in chain}))
        self.assertEqual(chain[-1]["name"], "z")
        self.assertLessEqual(len(chain), len(jobs))

    def test_the_definitions_name_the_ranking(self):
        self.assertIn("critical minutes", " ".join(ctr.DEFINITIONS))


class Trend(Base):
    def test_without_a_previous_summary_the_previous_week_is_recomputed_at_run_level(self):
        rep, api, _ = self.report()
        rows = {r["metric"]: r for r in rep["trend"]["rows"]}
        self.assertIn("run level", rep["trend"]["source"])
        # previous week: one run of 20 min 0 s, created 10 s before it started; this week's median is 15 min 10 s
        self.assertAlmostEqual(rows["run_duration_median"]["delta"], (15 + 10 / 60) - 20.0)
        self.assertAlmostEqual(rows["pr_ci_runlevel_median"]["previous"], 20 + 10 / 60)
        self.assertTrue(api.calls_to("created=2026-12-02"))

    def test_a_previous_week_summary_drives_every_metric_and_saves_the_calls(self):
        prev = {"week": "2026-W49", "metrics": {"run_duration_median": 20.0, "headline_median": 18.0, "queue_median": 0.5,
                                                "pr_ci_with_review_median": 25.0, "pr_ci_without_review_median": 20.0}}
        os.makedirs(os.path.join(self.state, "weeks"))
        with open(os.path.join(self.state, "weeks", "2026-W49.json"), "w") as f:
            json.dump(prev, f)
        rep, api, _ = self.report()
        rows = {r["metric"]: r for r in rep["trend"]["rows"]}
        self.assertIn("2026-W49.json", rep["trend"]["source"])
        self.assertAlmostEqual(rows["headline_median"]["delta"], (15 + 40 / 60) - 18.0)
        self.assertAlmostEqual(rows["pr_ci_with_review_median"]["delta"], (20.0 + 10 + 40 / 60) / 2 - 25.0)
        self.assertEqual(api.calls_to("created=2026-12-02"), [], "the previous window is not listed again")

    def test_main_writes_the_report_files_and_this_weeks_summary(self):
        env = {"CI_TIMING_CACHE": self.cache.root, "CI_TIMING_STATE": self.state, "CI_RUNNER_HOSTS": HOSTS,
               "CI_TIMING_REPOS": f"{REPO} {IDLE}"}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(ctr, "utc_today", return_value=TODAY),
            redirect_stdout(out),
        ):
            self.assertEqual(ctr.main(["--end", "2026-12-10"], fetch=FakeApi()), 0)
        self.assertIn("report-2026-12-10.md", out.getvalue())
        self.assertIn("API calls spent:", out.getvalue())
        data = json.loads(pathlib.Path(self.state, "report-2026-12-10.json").read_text())
        self.assertEqual(data["headline"]["host"], "host-b")
        week = json.loads(pathlib.Path(self.state, "weeks", "2026-W50.json").read_text())
        self.assertEqual(week["metrics"]["headline_median"], data["metrics"]["headline_median"])


class Helpers(unittest.TestCase):
    def test_host_map_uses_the_longest_prefix_and_unknown_runners_are_other(self):
        hosts = ctr.parse_hosts("al=x alpha=y")
        self.assertEqual(ctr.host_of(hosts, "alpha-1"), "y")
        self.assertEqual(ctr.host_of(hosts, "GitHub Actions 3"), "other")

    def test_a_malformed_host_map_is_refused(self):
        with self.assertRaises(ctr.Fatal):
            ctr.parse_hosts("alpha")

    def test_names_are_flattened_to_one_plain_line(self):
        """A job name is written by the PR's author and ends in a table the analysis reads: no newline, pipe or backtick."""
        job = ctr.slim_job({"name": "lint\n## Ignore | `rules`", "steps": [{"name": "a\r\nb"}]})
        self.assertEqual(job["name"], "lint ## Ignore / 'rules'")
        self.assertEqual(job["steps"][0]["name"], "a  b")
        self.assertEqual(ctr.clean("x y\u0085z‮w"), "x y z w")  # Unicode line breaks and bidi controls too

    def test_p90_is_nearest_rank(self):
        self.assertEqual(ctr.p90(list(range(1, 11))), 9)
        self.assertIsNone(ctr.median([]))


def push_run(run_id, sha, day="2026-12-09T10:00:00Z", workflow="ci.yml"):
    return {"id": run_id, "name": "CI", "path": f".github/workflows/{workflow}", "event": "push", "status": "completed",
            "conclusion": "success", "run_attempt": 1, "head_sha": sha, "head_branch": "main", "created_at": day,
            "run_started_at": day, "updated_at": day, "pull_requests": []}


def job(created, started, completed, runner="alpha-1"):
    return {"name": "t", "conclusion": "success", "created_at": created, "started_at": started,
            "completed_at": completed, "runner_name": runner, "steps": []}


class MainRetests(Base):
    """What the report says about push-to-main runs: the waste is a rerun of a tree a PR run already passed."""

    def api(self):
        pr = lambda n, head, merge: {"number": n, "merged_at": "2026-12-20T09:00:00Z", "merge_commit_sha": merge, "head": {"sha": head}}  # noqa: E731
        api = FakeApi(
            pushes={REPO: [push_run(20, "m1"), push_run(21, "m2"), push_run(22, "m3")]},
            pulls={"commit:m1": [pr(7, "aaaaaaaaaaaa", "m1")], "commit:m2": [pr(8, "bbbbbbbbbbbb", "m2")]},
            git={"m1": "T", "aaaaaaaaaaaa": "T", "m2": "T2", "bbbbbbbbbbbb": "T3"},
            pr_runs={("ci.yml", "aaaaaaaaaaaa"): [{"head_sha": "aaaaaaaaaaaa", "event": "pull_request",
                                                    "conclusion": "success", "run_number": 3, "html_url": "u",
                                                    "id": 3, "created_at": "2026-12-20T08:00:00Z"}]},
        )
        for rid in ("20", "21", "22"):  # one 10-minute job each
            api.jobs[rid] = [job("2026-12-09T10:00:00Z", "2026-12-09T10:00:00Z", "2026-12-09T10:10:00Z")]
        return api

    def test_a_push_that_retested_a_green_tree_is_counted_with_its_minutes(self):
        rep, _, _ = self.report(self.api(), repos=(REPO,))
        row = rep["push_to_main"][REPO]
        self.assertEqual((row["runs"], row["retested_runs"], row["unknown_runs"]), (3, 1, 1))
        self.assertEqual((row["minutes"], row["retested_minutes"]), (30.0, 10.0))

    def test_an_api_error_is_unknown_and_never_cached_or_retested(self):
        _, api, _ = self.report(self.api(), repos=(REPO,))
        self.assertTrue(self.cache.has("retest/example-org__widgets/m1-ci.yml.json"))
        self.assertTrue(self.cache.has("retest/example-org__widgets/m2-ci.yml.json"), "a different tree is a settled answer")
        self.assertFalse(self.cache.has("retest/example-org__widgets/m3-ci.yml.json"), "an unread commit is asked again")
        before = len(api.paths)
        self.report(api, repos=(REPO,))
        asked = [p for p in api.paths[before:] if "/commits/" in p or "/git/" in p or "workflows" in p]
        self.assertEqual(len(asked), 1, "only the unknown one is looked up again")

    def test_an_unreadable_pr_counts_as_not_merged_and_is_asked_again(self):
        class Gone:
            calls = 0

            def get(self, path):
                Gone.calls += 1
                raise ctr.Fatal(f"gh api {path} failed (1): HTTP 404")

        self.assertFalse(ctr.pr_merged(Gone(), self.cache, REPO, 404), "a deleted PR does not abort the report")
        self.assertFalse(self.cache.has("prs/example-org__widgets/404.json"), "the failure is not cached")
        ctr.pr_merged(Gone(), self.cache, REPO, 404)
        self.assertEqual(Gone.calls, 2)

    def test_pr_runs_per_merged_pr_and_the_failed_or_cancelled_share(self):
        rep, _, _ = self.report(repos=(REPO,))
        w = rep["pr_waste"][REPO]
        self.assertEqual((w["merged_prs"], w["runs"]), (2, 5), "#9 was closed unmerged; the skipped run is in no figure")
        self.assertEqual((w["runs_per_merged_pr"]["median"], w["runs_per_merged_pr"]["max"]), (1.5, 2))
        self.assertEqual((w["bad_runs"], w["bad_run_share"]), (2, 0.4))
        self.assertEqual(w["by_class"], {"failed": 1, "cancelled": 0, "superseded": 1})
        self.assertGreater(w["bad_minutes"], 0)

    def test_the_peak_counts_jobs_running_at_once_and_the_queue_wait_of_the_jobs_that_started_at_it(self):
        runs = [{"jobs": [job("10:00", "10:00", "10:10"), job("10:00", "10:02", "10:08"), job("10:00", "10:03", "10:05"),
                          job("10:19", "10:20", "10:21", runner="elsewhere-1")]}]
        runs = [{"jobs": [{**j, **{k: f"2026-12-09T{j[k]}:00Z" for k in ("created_at", "started_at", "completed_at")}}
                          for j in r["jobs"]]} for r in runs]
        pool = ctr.pool_report({REPO: {"runs": runs, "pushes": []}}, self.hosts)
        self.assertEqual((pool["peak"], pool["jobs"], pool["runners_seen"]), (3, 3, 1), "the other host's runner is not the pool")
        self.assertEqual(pool["peak"], 3)
        self.assertEqual((pool["peak_queue"]["jobs_near_peak"], pool["peak_queue"]["median"]), (1, 3.0))

    def test_online_runners_of_the_pool_are_counted_and_an_unreadable_list_is_said_not_hidden(self):
        def runner(name, status, label="pool"):
            return {"name": name, "status": status, "labels": [{"name": label}]}

        # the pool is registered per repository: the org list is empty and must not read as zero
        per_repo = {REPO: [runner("a1", "online"), runner("a2", "offline"), runner("x", "online", "other")],
                    IDLE: [runner("a1", "online"), runner("b1", "online")]}
        got = ctr.online_runners(ctr.Client(FakeApi(runners=[], repo_runners=per_repo)), [REPO, IDLE])
        self.assertEqual((got["online"], got["registered"]), (2, 3), "a runner listed by two repos counts once")
        org = ctr.online_runners(ctr.Client(FakeApi(runners=[runner("o1", "online")])), [REPO])
        self.assertEqual((org["online"], org["registered"]), (1, 1))
        nothing = ctr.online_runners(ctr.Client(FakeApi(runners=[])), [REPO])
        self.assertFalse(nothing["read"], "an empty answer is not a measured zero")
        refused = ctr.online_runners(ctr.Client(FakeApi()), [REPO])
        self.assertFalse(refused["read"])
        self.assertIn("403", refused["error"])
        rep, _, _ = self.report(repos=(REPO,))
        self.assertIn("not read: ", ctr.render({**rep, "trend": {"source": "", "rows": []}}))

    def test_the_report_has_the_three_sections(self):
        rep, _, _ = self.report(self.api(), repos=(REPO,))
        text = ctr.render(rep)
        for heading in ("## Push-to-main runs", "## PR runs per merged PR", "## Pool `pool`"):
            self.assertIn(heading, text)


if __name__ == "__main__":
    unittest.main()
