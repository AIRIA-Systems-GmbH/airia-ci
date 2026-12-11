#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""Weekly CI timing report: where does the PR CI time go, per repo, job, step and host.

Reads the timing data GitHub already holds (the Actions API); nothing here runs in CI and nothing
here can block a run. Read-only on GitHub: only `gh api` GET calls. Any gh or JSON error exits
non-zero with the command and stderr; a run listing that returns fewer runs than its total_count
fails instead of reporting a truncated week.

Usage: ci-timing-report.py [--days 7] [--end YYYY-MM-DD] [--repos a,b] [--dry-run-budget]

Settings (environment, else the operator env file, see runners/README.md):
  CI_RUNNER_HOSTS   prefix=label, space-separated: which runner_name prefix is which host (required)
  CI_TIMING_REPOS   space-separated owner/repo list that replaces the org enumeration (optional)
  CI_TIMING_CACHE   cache directory (default ~/.cache/airia-ci/ci-timing)
  CI_TIMING_STATE   state directory (default ~/.local/share/airia-ci/ci-timing)
"""

import argparse
import collections
import concurrent.futures as cf
import datetime
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import unicodedata

ORG = "AIRIA-Systems-GmbH"
START_MIN = 1500  # refuse to start with fewer core API calls left than this
STOP_BELOW = 500  # stop cleanly when the budget falls below this
RESYNC_EVERY = 100  # re-read rate_limit (free) every N calls: other lanes spend the same budget
CACHE_AFTER_DAYS = 2  # a day list is cached once the day is older than this
MAX_QUERY = 1000  # GitHub returns at most this many runs for one list query
REVIEW = "claude-review"
RESPONDER = ("claude.yml", "Claude Code")
TOP = 10

DEFINITIONS = [
    "queue wait of a job = started_at - created_at (a `needs:` job's created_at is when it became runnable). "
    "execution = completed_at - started_at.",
    "run duration = updated_at - run_started_at (last attempt).",
    "PR CI time of a head = for one (repo, head_sha), from the earliest created_at to the latest completion over "
    "all its pull_request workflow runs of the window, counted only when every run of that head concluded success. "
    "Reported with and without the Claude review job (a job whose name contains `claude-review`, case-insensitive; "
    "without = latest completion of any other job).",
    "critical path of a head = a chain of jobs of one run: start from the non-review job that completed last; its "
    "predecessor is the job of the same run with the latest completed_at <= its created_at (GitHub creates a `needs:` "
    "job when its dependencies complete), taken only when its created_at is later than the run's earliest job "
    "created_at; repeat until none. The host of a head = host of the chain job with the longest execution.",
    "host slowdown = for each (repo, workflow, job name) with successful samples on 2+ hosts, the ratio of that "
    "host's median execution to the fastest host's median; reported as the median ratio per host with n.",
    "slowest host = the host with the highest median slowdown. HEADLINE = median PR CI time (without review) over "
    "heads whose critical-path host is the slowest host; also reported over all heads.",
    "Medians come from successful runs only. Failed, cancelled and superseded runs (cancelled while a later run of "
    "the same workflow and branch exists) are counted and summed separately. Skipped jobs and the comment-driven "
    "`Claude Code` responder are in no statistic.",
    "top jobs on the critical path are aggregated per (repo, workflow, job) over the heads where the job is on the "
    "chain and ranked by critical minutes = the sum of its execution over those heads; at most 10 are shown.",
]


class Fatal(Exception):
    """A failure that must stop the run: the message is printed, the exit code is 1."""


class BudgetStop(Exception):
    """The API budget is too low to start or to go on: the message is printed, the exit code is 2."""


# ---------------------------------------------------------------- settings


def config(name, default=None):
    """NAME from the environment, else from runners.env (see runners/README.md)."""
    if os.environ.get(name):
        return os.environ[name]
    conf = os.environ.get("AIRIA_CI_RUNNERS_ENV", os.path.expanduser("~/.config/airia-ci/runners.env"))
    if os.path.exists(conf):
        with open(conf) as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key == name:
                    return value.strip("'\"")
    if default is not None:
        return default
    sys.exit(f"set {name} in {conf}")


def parse_hosts(text):
    """`prefix=label prefix=label` -> {prefix: label}."""
    out = {}
    for item in text.split():
        prefix, sep, label = item.partition("=")
        if not sep or not prefix or not label:
            raise Fatal(f"CI_RUNNER_HOSTS: {item!r} is not prefix=label")
        out[prefix] = label
    return out


def host_of(hosts, runner_name):
    """The host label of a runner_name: the longest matching prefix, else `other`."""
    best = ""
    for prefix in hosts:
        if runner_name.startswith(prefix) and len(prefix) > len(best):
            best = prefix
    return hosts[best] if best else "other"


# ---------------------------------------------------------------- API client


def gh_fetch(path):
    cmd = ["gh", "api", path]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise Fatal(f"{' '.join(cmd)} failed ({p.returncode}): {p.stderr.strip()}")
    try:
        return json.loads(p.stdout)
    except ValueError as e:
        raise Fatal(f"{' '.join(cmd)} returned invalid JSON: {e}") from e


class Client:
    """Counts the API calls and watches the shared budget; `fetch` is injectable for tests."""

    def __init__(self, fetch=gh_fetch, resync=RESYNC_EVERY):
        self.fetch = fetch
        self.resync = resync
        self.calls = 0
        self.remaining = None
        self._synced_at = 0
        self._lock = threading.Lock()

    def sync(self):
        data = self.fetch("rate_limit")  # reading the limit is not counted against it
        self.remaining = data["resources"]["core"]["remaining"]
        self._synced_at = self.calls
        return self.remaining

    def start(self):
        remaining = self.sync()
        if remaining < START_MIN:
            raise BudgetStop(f"refusing to start: {remaining} core API calls left, need at least {START_MIN}")

    def get(self, path):
        with self._lock:
            if self.remaining is not None:
                if self.remaining < STOP_BELOW:
                    raise BudgetStop(
                        f"stopping: {self.remaining} core API calls left, below {STOP_BELOW}; "
                        "the cache keeps everything fetched so far, run again later"
                    )
                self.remaining -= 1
            self.calls += 1
            if self.remaining is not None and self.calls - self._synced_at >= self.resync:
                self.sync()
        return self.fetch(path)


class Cache:
    """JSON files under one directory; a corrupt file is an error, never a silent miss."""

    def __init__(self, root):
        self.root = root

    def path(self, rel):
        return os.path.join(self.root, rel)

    def has(self, rel):
        return os.path.exists(self.path(rel))

    def read(self, rel):
        p = self.path(rel)
        if not os.path.exists(p):
            return None
        try:
            with open(p) as f:
                return json.load(f)
        except ValueError as e:
            raise Fatal(f"corrupt cache file {p}: {e}") from e

    def write(self, rel, obj):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, p)


# ---------------------------------------------------------------- collection


class TooMany(Exception):
    pass


def paged(client, path, key, max_total=None):
    """All items of a list endpoint; fails unless the number fetched equals total_count."""
    sep = "&" if "?" in path else "?"
    items, page, total = [], 1, 0
    while True:
        data = client.get(f"{path}{sep}per_page=100&page={page}")
        total = data["total_count"]
        if max_total is not None and total > max_total:
            raise TooMany(total)
        got = data[key]
        items += got
        if not got or len(items) >= total:
            break
        page += 1
    if len(items) != total:
        raise Fatal(f"{path}: fetched {len(items)} {key} but total_count is {total}; refusing a truncated listing")
    return items


def clean(text):
    """A workflow, job or step name is set by whoever writes the workflow (a PR can): keep it one plain line."""
    flat = "".join(" " if unicodedata.category(c) in ("Zl", "Zp") or unicodedata.category(c)[0] == "C" else c for c in str(text or ""))
    return flat.replace("|", "/").replace("`", "'").strip()


def slim_run(r):
    return {
        "id": r["id"],
        "name": clean(r.get("name")),
        "path": r.get("path") or "",
        "status": r.get("status"),
        "conclusion": r.get("conclusion"),
        "run_attempt": r.get("run_attempt") or 1,
        "head_sha": r.get("head_sha"),
        "head_branch": r.get("head_branch"),
        "created_at": r.get("created_at"),
        "run_started_at": r.get("run_started_at"),
        "updated_at": r.get("updated_at"),
        "prs": [p.get("number") for p in r.get("pull_requests") or []],
    }


def slim_job(j):
    return {
        "name": clean(j.get("name")),
        "conclusion": j.get("conclusion"),
        "created_at": j.get("created_at"),
        "started_at": j.get("started_at"),
        "completed_at": j.get("completed_at"),
        "runner_name": j.get("runner_name") or "",
        "steps": [
            {
                "name": clean(s.get("name")),
                "conclusion": s.get("conclusion"),
                "started_at": s.get("started_at"),
                "completed_at": s.get("completed_at"),
            }
            for s in j.get("steps") or []
        ],
    }


def is_responder(run):
    return run["path"].split("@")[0].rsplit("/", 1)[-1] == RESPONDER[0] or run["name"] == RESPONDER[1]


def slug(repo):
    return repo.replace("/", "__")


def day_cacheable(day, today):
    return (today - day).days > CACHE_AFTER_DAYS


def day_rel(repo, day):
    return f"days/{slug(repo)}/{day.isoformat()}.json"


def fetch_day(client, repo, day):
    base = f"repos/{repo}/actions/runs?event=pull_request"
    try:
        runs = paged(client, f"{base}&created={day.isoformat()}", "workflow_runs", MAX_QUERY)
    except TooMany:
        runs = []
        for h in range(24):
            span = f"{day.isoformat()}T{h:02d}:00:00Z..{day.isoformat()}T{h:02d}:59:59Z"
            try:
                runs += paged(client, f"{base}&created={span}", "workflow_runs", MAX_QUERY)
            except TooMany as e:
                raise Fatal(f"{repo} {day} hour {h}: {e.args[0]} runs in one hour, more than the API returns") from e
    return [slim_run(r) for r in runs]


def day_runs(client, cache, repo, day, today):
    """The pull_request runs created on one UTC day; a settled day comes from the cache."""
    rel = day_rel(repo, day)
    if day_cacheable(day, today):
        hit = cache.read(rel)
        if hit is not None:
            return hit["runs"]
    runs = fetch_day(client, repo, day)
    if day_cacheable(day, today):
        cache.write(rel, {"runs": runs})
    return runs


def jobs_rel(repo, run):
    return f"jobs/{slug(repo)}/{run['id']}-{run['run_attempt']}.json"


def needs_jobs(run):
    return run["status"] == "completed" and run["conclusion"] != "skipped" and not is_responder(run)


def run_jobs(client, cache, repo, run):
    """The jobs of one completed run attempt; a completed run's jobs never change, so a hit costs nothing."""
    rel = jobs_rel(repo, run)
    hit = cache.read(rel)
    if hit is not None:
        return hit["jobs"]
    path = f"repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    jobs = [slim_job(j) for j in paged(client, path, "jobs")]
    cache.write(rel, {"jobs": jobs})
    return jobs


def org_repos(client):
    repos, page = [], 1
    while True:
        data = client.get(f"orgs/{ORG}/repos?type=all&per_page=100&page={page}")
        repos += data
        if len(data) < 100:
            break
        page += 1
    return sorted(r["full_name"] for r in repos if not r.get("archived") and not r.get("disabled"))


def window_days(end, days):
    return [end - datetime.timedelta(days=days - 1 - i) for i in range(days)]


def has_runs(client, cache, repo, first, today, days):
    """One list call tells whether a repository has any run in the window; a cached day answers for free."""
    for d in days:
        if day_cacheable(d, today):
            hit = cache.read(day_rel(repo, d))
            if hit is not None and hit["runs"]:
                return True
    data = client.get(f"repos/{repo}/actions/runs?event=pull_request&per_page=1&created=%3E%3D{first.isoformat()}")
    return data["total_count"] > 0


def collect(client, cache, repos, cur_days, prev_days, today, jobs_workers=8):
    """{repo: {"runs": [...with jobs...], "prev": [...]}} and the repos skipped for having no runs."""
    out, skipped = {}, []
    probe_days = prev_days + cur_days
    for repo in repos:
        if not has_runs(client, cache, repo, probe_days[0], today, probe_days):
            skipped.append(repo)
            continue
        runs = [r for d in cur_days for r in day_runs(client, cache, repo, d, today)]
        prev = [r for d in prev_days for r in day_runs(client, cache, repo, d, today)]
        runs = [r for r in runs if not is_responder(r)]
        prev = [r for r in prev if not is_responder(r)]
        todo = [r for r in runs if needs_jobs(r)]
        with cf.ThreadPoolExecutor(max_workers=jobs_workers) as ex:
            for r, jobs in zip(todo, ex.map(lambda r, repo=repo: run_jobs(client, cache, repo, r), todo), strict=True):
                r["jobs"] = jobs
        out[repo] = {"runs": runs, "prev": prev}
    return out, skipped


def estimate(client, cache, repos, cur_days, prev_days, today):
    """Calls a run would cost from the cache state: exact for cached days, a lower bound for the rest."""
    lists = jobs = unknown_days = 0
    for repo in repos:
        lists += 1  # the has-runs probe
        for d in prev_days + cur_days:
            hit = cache.read(day_rel(repo, d)) if day_cacheable(d, today) else None
            if hit is None:
                lists += 1
                unknown_days += d in cur_days
                continue
            if d in cur_days:
                jobs += sum(1 for r in hit["runs"] if needs_jobs(r) and not cache.has(jobs_rel(repo, r)))
    return lists, jobs, unknown_days


# ---------------------------------------------------------------- statistics


def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def mins(a, b):
    if not a or not b:
        return None
    return max((ts(b) - ts(a)).total_seconds() / 60.0, 0.0)


def median(xs):
    return statistics.median(xs) if xs else None


def p90(xs):
    if not xs:
        return None
    s = sorted(xs)
    return s[math.ceil(0.9 * len(s)) - 1]


def stat(xs):
    return {"n": len(xs), "median": median(xs), "p90": p90(xs)}


def run_minutes(run):
    return mins(run["run_started_at"] or run["created_at"], run["updated_at"])


def classify(run, latest):
    if run["status"] != "completed":
        return "incomplete"
    c = run["conclusion"]
    if c in ("success", "skipped"):
        return c
    if c == "failure":
        return "failed"
    if c == "cancelled":
        later = latest.get((run["name"], run["head_branch"]), "") > run["created_at"]
        return "superseded" if later else "cancelled"
    return "other"


def valid_job(j):
    return bool(j["runner_name"]) and j["conclusion"] != "skipped" and bool(j["started_at"]) and bool(j["completed_at"])


def is_review(job):
    return REVIEW in job["name"].lower()


def run_level(runs):
    """Run-level numbers (list pages only): run duration and a run-level PR CI time with review."""
    latest = collections.defaultdict(str)
    for r in runs:
        k = (r["name"], r["head_branch"])
        latest[k] = max(latest[k], r["created_at"])
    cls = [(r, classify(r, latest)) for r in runs]
    durations = [run_minutes(r) for r, c in cls if c == "success"]
    heads = collections.defaultdict(list)
    for r, c in cls:
        if c != "skipped":
            heads[r["head_sha"]].append((r, c))
    pr_ci = []
    for members in heads.values():
        if all(c == "success" for _, c in members):
            pr_ci.append(mins(min(r["created_at"] for r, _ in members), max(r["updated_at"] for r, _ in members)))
    return {"run_duration": stat(durations), "pr_ci_runlevel": stat(pr_ci)}


def critical_chain(run, last):
    """The `needs:` chain that ends in `last`, first job first, within one run (review excluded).

    GitHub creates a `needs:` job when its dependencies complete, so a job's predecessor is the job of
    the same run with the latest completed_at <= its created_at; a job created at the run's start
    waited on nothing and has none.
    """
    pool = [j for j in run.get("jobs") or [] if valid_job(j)]
    first_created = min(ts(j["created_at"]) for j in pool)
    others = [j for j in pool if not is_review(j)]
    chain = [last]
    seen = {id(last)}  # a job on the chain is never a candidate again: jobs completing in one second would loop
    while ts(chain[-1]["created_at"]) > first_created:
        before = [j for j in others if id(j) not in seen and ts(j["completed_at"]) <= ts(chain[-1]["created_at"])]
        if not before:
            break
        chain.append(max(before, key=lambda j: ts(j["completed_at"])))
        seen.add(id(chain[-1]))
    return chain[::-1]


def analyse(data, hosts):
    """Every number of the report, from {repo: {"runs": [...with jobs...]}}."""
    repo_runs = collections.defaultdict(list)
    wf_runs = collections.defaultdict(list)
    buckets = collections.defaultdict(lambda: [0, 0.0])
    jobs, steps, heads = [], collections.defaultdict(list), []
    all_success = []
    for repo, d in data.items():
        latest = collections.defaultdict(str)
        for r in d["runs"]:
            k = (r["name"], r["head_branch"])
            latest[k] = max(latest[k], r["created_at"])
        by_head = collections.defaultdict(list)
        for r in d["runs"]:
            c = classify(r, latest)
            r["class"] = c
            if c == "skipped":
                continue
            by_head[r["head_sha"]].append(r)
            m = run_minutes(r)
            if c == "success":
                repo_runs[repo].append(m)
                wf_runs[(repo, r["name"])].append(m)
                all_success.append(m)
                for j in r.get("jobs") or []:
                    if not valid_job(j):
                        continue
                    host = host_of(hosts, j["runner_name"])
                    jobs.append(
                        {
                            "repo": repo,
                            "workflow": r["name"],
                            "job": j["name"],
                            "host": host,
                            "queue": mins(j["created_at"], j["started_at"]) or 0.0,
                            "exec": mins(j["started_at"], j["completed_at"]),
                            "ok": j["conclusion"] == "success",
                            "completed_at": j["completed_at"],
                        }
                    )
                    for s in j["steps"]:
                        if s["started_at"] and s["completed_at"] and s["conclusion"] != "skipped":
                            steps[(repo, r["name"], j["name"], s["name"])].append(mins(s["started_at"], s["completed_at"]))
            else:
                b = buckets[(repo, c)]
                b[0] += 1
                b[1] += m or 0.0
        for sha, members in by_head.items():
            if not all(r["class"] == "success" for r in members):
                continue
            hjobs = [(r, j) for r in members for j in r.get("jobs") or [] if valid_job(j)]
            if not hjobs:
                continue
            start = min(r["created_at"] for r in members)
            end_all = max(j["completed_at"] for _, j in hjobs)
            rest = [(r, j) for r, j in hjobs if not is_review(j)]
            h = {"repo": repo, "head": sha[:10], "with_review": mins(start, end_all), "without_review": None, "host": None}
            if rest:
                r, j = max(rest, key=lambda rj: rj[1]["completed_at"])
                h["without_review"] = mins(start, j["completed_at"])
                h["chain"] = [
                    {
                        "workflow": r["name"],
                        "job": cj["name"],
                        "exec": mins(cj["started_at"], cj["completed_at"]),
                        "queue": mins(cj["created_at"], cj["started_at"]) or 0.0,
                        "host": host_of(hosts, cj["runner_name"]),
                    }
                    for cj in critical_chain(r, j)
                ]
                h["host"] = max(h["chain"], key=lambda c: c["exec"])["host"]
            heads.append(h)

    ok_jobs = [j for j in jobs if j["ok"]]
    # host slowdown
    samples = collections.defaultdict(lambda: collections.defaultdict(list))
    for j in ok_jobs:
        if j["host"] != "other":
            samples[(j["repo"], j["workflow"], j["job"])][j["host"]].append(j["exec"])
    ratios = collections.defaultdict(list)
    for per_host in samples.values():
        if len(per_host) < 2:
            continue
        med = {h: median(v) for h, v in per_host.items()}
        fastest = min(med.values())
        if fastest <= 0:
            continue
        for h, m in med.items():
            ratios[h].append(m / fastest)
    host_rows = {}
    for h in sorted({j["host"] for j in jobs}):
        hj = [j for j in jobs if j["host"] == h]
        host_rows[h] = {
            "jobs": len(hj),
            "queue": stat([j["queue"] for j in hj]),
            "exec": stat([j["exec"] for j in hj]),
            "slowdown_median": median(ratios.get(h, [])),
            "slowdown_n": len(ratios.get(h, [])),
        }
    slow = [(v["slowdown_median"], h) for h, v in host_rows.items() if v["slowdown_median"] is not None]
    slowest = max(slow)[1] if slow else None
    without = [h["without_review"] for h in heads if h["without_review"] is not None]
    on_slowest = [h["without_review"] for h in heads if h["host"] == slowest and h["without_review"] is not None]
    headline = {"host": slowest, "slowest_host": stat(on_slowest), "all_heads": stat(without)}

    # bottlenecks
    by_job = collections.defaultdict(list)
    for j in ok_jobs:
        by_job[(j["repo"], j["workflow"], j["job"])].append(j)
    top_total = sorted(
        (
            {
                "repo": k[0], "workflow": k[1], "job": k[2], "n": len(v),
                "total_minutes": sum(x["exec"] for x in v),
                "exec": stat([x["exec"] for x in v]), "queue": stat([x["queue"] for x in v]),
            }
            for k, v in by_job.items()
        ),
        key=lambda r: -r["total_minutes"],
    )[:TOP]
    crit = collections.defaultdict(list)
    for h in heads:
        for c in h.get("chain", []):
            crit[(h["repo"], c["workflow"], c["job"])].append(c["exec"])
    top_critical = sorted(
        (
            {
                "repo": k[0], "workflow": k[1], "job": k[2], "critical_in_heads": len(v),
                "critical_minutes": sum(v), "exec": stat(v),
            }
            for k, v in crit.items()
        ),
        key=lambda r: -r["critical_minutes"],
    )[:TOP]
    top_steps = sorted(
        (
            {"repo": k[0], "workflow": k[1], "job": k[2], "step": k[3], "total_minutes": sum(v), **stat(v)}
            for k, v in steps.items()
        ),
        key=lambda r: -r["total_minutes"],
    )[:TOP]

    def group(rows, key):
        g = collections.defaultdict(list)
        for r in rows:
            g[key(r)].append(r)
        return g

    pr_ci = {}
    for repo, hs in group(heads, lambda h: h["repo"]).items():
        pr_ci[repo] = {
            "with_review": stat([h["with_review"] for h in hs]),
            "without_review": stat([h["without_review"] for h in hs if h["without_review"] is not None]),
        }
    queue_exec_repo = {
        repo: {"queue": stat([j["queue"] for j in js]), "exec": stat([j["exec"] for j in js])}
        for repo, js in group(jobs, lambda j: j["repo"]).items()
    }
    buckets_out = [{"repo": k[0], "kind": k[1], "runs": v[0], "minutes": v[1]} for k, v in sorted(buckets.items())]
    rl = run_level([r for d in data.values() for r in d["runs"]])
    metrics = {
        "run_duration_median": median(all_success),
        "run_duration_p90": p90(all_success),
        "runs_success_n": len(all_success),
        "pr_ci_with_review_median": median([h["with_review"] for h in heads]),
        "pr_ci_without_review_median": median(without),
        "pr_ci_runlevel_median": rl["pr_ci_runlevel"]["median"],
        "headline_median": headline["slowest_host"]["median"],
        "queue_median": median([j["queue"] for j in jobs]),
        "exec_median": median([j["exec"] for j in jobs]),
        "heads_n": len(heads),
    }
    return {
        "metrics": metrics,
        "headline": headline,
        "per_repo": {r: stat(v) for r, v in sorted(repo_runs.items())},
        "per_workflow": [{"repo": k[0], "workflow": k[1], **stat(v)} for k, v in sorted(wf_runs.items())],
        "pr_ci_per_repo": pr_ci,
        "queue_exec_per_repo": queue_exec_repo,
        "not_successful": buckets_out,
        "top_jobs_by_total_minutes": top_total,
        "top_jobs_on_critical_path": top_critical,
        "top_steps_by_total_minutes": top_steps,
        "hosts": host_rows,
        "heads": heads,
    }


def trend(cur_metrics, prev_metrics, source):
    rows = []
    for name, cur in cur_metrics.items():
        prev = prev_metrics.get(name)
        if isinstance(cur, (int, float)) and isinstance(prev, (int, float)) and name != "runs_success_n":
            rows.append({"metric": name, "current": cur, "previous": prev, "delta": cur - prev})
    return {"source": source, "rows": rows}


def iso_week(day):
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


# ---------------------------------------------------------------- output


def f(x):
    return "-" if x is None else f"{x:.1f}"


def table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return out


def render(rep):
    L = [f"# CI timing report, week ending {rep['end']} ({rep['days']} days)", "", "## Definitions", ""]
    L += [f"- {d}" for d in DEFINITIONS]
    h = rep["headline"]
    L += ["", "## Headline (target: median PR CI time below 10 minutes on the slowest host)", ""]
    L += [
        f"- slowest host: {h['host'] or 'n/a'}",
        f"- median PR CI time (without review), heads whose critical-path host is the slowest host: "
        f"{f(h['slowest_host']['median'])} min (n={h['slowest_host']['n']})",
        f"- median PR CI time (without review), all heads: {f(h['all_heads']['median'])} min (n={h['all_heads']['n']})",
    ]
    L += ["", "## Trend", "", f"source: {rep['trend']['source']}", ""]
    L += table(
        ["metric", "this week", "previous", "delta"],
        [[r["metric"], f(r["current"]), f(r["previous"]), f"{r['delta']:+.1f}"] for r in rep["trend"]["rows"]],
    )
    L += ["", "## Run duration per repo (successful runs, minutes)", ""]
    L += table(["repo", "n", "median", "p90"], [[k, v["n"], f(v["median"]), f(v["p90"])] for k, v in rep["per_repo"].items()])
    L += ["", "## Run duration per workflow", ""]
    L += table(
        ["repo", "workflow", "n", "median", "p90"],
        [[w["repo"], w["workflow"], w["n"], f(w["median"]), f(w["p90"])] for w in rep["per_workflow"]],
    )
    L += ["", "## PR CI time per repo (minutes)", ""]
    L += table(
        ["repo", "heads", "with review median", "p90", "without review median", "p90"],
        [
            [k, v["with_review"]["n"], f(v["with_review"]["median"]), f(v["with_review"]["p90"]),
             f(v["without_review"]["median"]), f(v["without_review"]["p90"])]
            for k, v in rep["pr_ci_per_repo"].items()
        ],
    )
    L += ["", "## Queue wait vs execution per repo (minutes)", ""]
    L += table(
        ["repo", "jobs", "queue median", "queue p90", "exec median", "exec p90"],
        [
            [k, v["exec"]["n"], f(v["queue"]["median"]), f(v["queue"]["p90"]), f(v["exec"]["median"]), f(v["exec"]["p90"])]
            for k, v in rep["queue_exec_per_repo"].items()
        ],
    )
    L += ["", "## Hosts", ""]
    L += table(
        ["host", "jobs", "queue median", "queue p90", "exec median", "exec p90", "median slowdown", "n"],
        [
            [k, v["jobs"], f(v["queue"]["median"]), f(v["queue"]["p90"]), f(v["exec"]["median"]), f(v["exec"]["p90"]),
             "-" if v["slowdown_median"] is None else f"{v['slowdown_median']:.2f}", v["slowdown_n"]]
            for k, v in rep["hosts"].items()
        ],
    )
    L += ["", "## Top jobs by total execution minutes", ""]
    L += table(
        ["repo", "workflow", "job", "n", "total min", "exec median", "exec p90", "queue median"],
        [
            [r["repo"], r["workflow"], r["job"], r["n"], f(r["total_minutes"]), f(r["exec"]["median"]),
             f(r["exec"]["p90"]), f(r["queue"]["median"])]
            for r in rep["top_jobs_by_total_minutes"]
        ],
    )
    L += ["", "## Top jobs on the critical path by critical minutes", ""]
    L += table(
        ["repo", "workflow", "job", "heads on critical path", "critical minutes", "exec median", "exec p90"],
        [
            [
                r["repo"], r["workflow"], r["job"], r["critical_in_heads"], f(r["critical_minutes"]),
                f(r["exec"]["median"]), f(r["exec"]["p90"]),
            ]
            for r in rep["top_jobs_on_critical_path"]
        ],
    )
    L += ["", "## Top steps by total minutes", ""]
    L += table(
        ["repo", "workflow", "job", "step", "n", "total min", "median", "p90"],
        [
            [r["repo"], r["workflow"], r["job"], r["step"], r["n"], f(r["total_minutes"]), f(r["median"]), f(r["p90"])]
            for r in rep["top_steps_by_total_minutes"]
        ],
    )
    L += ["", "## Runs that were not successful (not in any median)", ""]
    L += table(
        ["repo", "kind", "runs", "minutes"],
        [[b["repo"], b["kind"], b["runs"], f(b["minutes"])] for b in rep["not_successful"]],
    )
    L += ["", f"Repositories without runs in the window (skipped): {', '.join(rep['skipped_repos']) or 'none'}"]
    L += [f"API calls spent: {rep['api_calls']}", ""]
    return "\n".join(L)


def build_report(client, cache, state, repos, hosts, end, days, today):
    cur_days = window_days(end, days)
    prev_end = end - datetime.timedelta(days=days)
    prev_days = window_days(prev_end, days)
    prev_file = os.path.join(state, "weeks", f"{iso_week(prev_end)}.json")
    prev_json = None
    if os.path.exists(prev_file):
        try:
            with open(prev_file) as fh:
                prev_json = json.load(fh)
        except ValueError as e:
            raise Fatal(f"corrupt weekly summary {prev_file}: {e}") from e
    data, skipped = collect(client, cache, repos, cur_days, [] if prev_json else prev_days, today)
    rep = analyse(data, hosts)
    if prev_json:
        rep["trend"] = trend(rep["metrics"], prev_json["metrics"], f"previous week's summary {os.path.basename(prev_file)}")
    else:
        prev_rl = run_level([r for d in data.values() for r in d["prev"]])
        cur = {"run_duration_median": rep["metrics"]["run_duration_median"],
               "pr_ci_runlevel_median": rep["metrics"]["pr_ci_runlevel_median"]}
        prev = {"run_duration_median": prev_rl["run_duration"]["median"],
                "pr_ci_runlevel_median": prev_rl["pr_ci_runlevel"]["median"]}
        rep["trend"] = trend(cur, prev, "previous week recomputed at run level (list pages, no jobs); "
                                        "pr_ci_runlevel_median = latest run update minus earliest creation, with review")
    rep.update(end=end.isoformat(), days=days, skipped_repos=skipped, api_calls=client.calls, definitions=DEFINITIONS,
               repos=sorted(data))
    return rep


def write_outputs(state, rep, end):
    os.makedirs(os.path.join(state, "weeks"), exist_ok=True)
    md = os.path.join(state, f"report-{end.isoformat()}.md")
    js = os.path.join(state, f"report-{end.isoformat()}.json")
    with open(md, "w") as fh:
        fh.write(render(rep))
    with open(js, "w") as fh:
        json.dump(rep, fh, indent=1)
    week = os.path.join(state, "weeks", f"{iso_week(end)}.json")
    with open(week, "w") as fh:
        json.dump({"week": iso_week(end), "end": end.isoformat(), "metrics": rep["metrics"]}, fh, indent=1)
    return md, js


def utc_today():
    return datetime.datetime.now(datetime.UTC).date()


def main(argv=None, fetch=gh_fetch):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--end", type=datetime.date.fromisoformat, default=None, help="last UTC day of the window (default today)")
    ap.add_argument("--repos", default="", help="comma-separated, owner/repo or just repo (default: the org's repos)")
    ap.add_argument("--dry-run-budget", action="store_true", help="print the calls a run would cost and exit")
    args = ap.parse_args(argv)
    today = utc_today()
    end = args.end or today
    cache = Cache(os.path.expanduser(config("CI_TIMING_CACHE", "~/.cache/airia-ci/ci-timing")))
    state = os.path.expanduser(config("CI_TIMING_STATE", "~/.local/share/airia-ci/ci-timing"))
    client = Client(fetch)
    try:
        hosts = {} if args.dry_run_budget else parse_hosts(config("CI_RUNNER_HOSTS"))
        client.start()
        if args.repos:
            repos = [r if "/" in r else f"{ORG}/{r}" for r in args.repos.split(",") if r]
        elif config("CI_TIMING_REPOS", ""):
            repos = config("CI_TIMING_REPOS").split()
        else:
            repos = org_repos(client)
        if args.dry_run_budget:
            cur = window_days(end, args.days)
            prev = window_days(end - datetime.timedelta(days=args.days), args.days)
            lists, jobs, unknown = estimate(client, cache, repos, cur, prev, today)
            print(f"repositories: {len(repos)}; API calls left: {client.remaining}")
            print(f"a run would cost at least {lists + jobs} calls: {lists} list calls, {jobs} jobs calls known from the cache")
            print(f"{unknown} uncached days of the window have jobs calls that are not known until they are listed")
            print(f"calls spent by this estimate: {client.calls}")
            return 0
        rep = build_report(client, cache, state, repos, hosts, end, args.days, today)
    except Fatal as e:
        sys.exit(f"ci-timing-report: {e}")
    except BudgetStop as e:
        print(f"ci-timing-report: {e}", file=sys.stderr)
        return 2
    md, js = write_outputs(state, rep, end)
    print(f"report: {md}\njson: {js}\nAPI calls spent: {client.calls}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
