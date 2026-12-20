# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""Was the tree of this push to main already tested green, by the same workflow, on the merged PR's head?

Deterministic, no model: GitHub's own answers compared. Any doubt (no PR, other tree, no green run, an
API error) is `tested=false`: the caller then runs everything. An API error never yields `tested=true`.

A green run that took a fast path tested only part of the tree (airia-ci#204). The `changes` action and the
Python gate mark such a run with a commit status `airia-ci/fast-path` on the PR head (an artifact marker hit
the org's artifact quota, so it never took effect). A run proves nothing when its head carries that status, or
when the statuses cannot all be listed.

LEGACY. Runs from before the status marker carry an artifact `airia-ci-fast-path-*` instead, which is still
read: a run proves nothing when it has one, when its artifacts cannot all be listed, when it was created before
the marker existed (MARKER_SINCE), or when the merge came so long after it that the marker may have expired
(MARKER_MAX_AGE). Delete the artifact reading once every run it could cover is older than the artifacts' 7 days.

Env: EVENT, REPO, SHA, WORKFLOW, GH_TOKEN, GITHUB_OUTPUT, GITHUB_STEP_SUMMARY.
`decide` is also used by runners/ci-timing-report.py (with its own budgeted `get`).
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import urllib.parse

# The fast-path marker's start: a pull_request run created earlier may have skipped tests without saying so.
MARKER_SINCE = "2026-12-20T00:00:00Z"
MARKER_PREFIX = "airia-ci-fast-path-"
# The marker that replaces it: a commit status on the PR head, posted by `changes` and the Python gate.
STATUS_CONTEXT = "airia-ci/fast-path"
# Inside the marker's 7-day artifact retention (airia-ci#223: short, so artifact storage drains).
MARKER_MAX_AGE = datetime.timedelta(days=5)


class ApiError(Exception):
    """A GitHub read failed; the answer is then `tested=false`."""


def gh_get(path: str):
    p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if p.returncode != 0:
        raise ApiError(f"gh api {path} failed ({p.returncode}): {p.stderr.strip()[:200]}")
    try:
        return json.loads(p.stdout)
    except ValueError as e:
        raise ApiError(f"gh api {path} returned invalid JSON: {e}") from e


def tree_of(get, repo: str, sha: str) -> str:
    tree = ((get(f"repos/{repo}/git/commits/{sha}") or {}).get("tree") or {}).get("sha")
    if not tree:
        raise ApiError(f"commit {sha} has no tree.sha")
    return tree


def timestamp(text: str) -> datetime.datetime:
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def not_proof(get, repo: str, run: dict, merged_at: str) -> str:
    """Why this green run does not show that the whole tree was tested; empty when it does."""
    created = run["created_at"]
    if timestamp(created) < timestamp(MARKER_SINCE):
        return f"was created {created}, before fast-path runs were marked ({MARKER_SINCE})"
    if timestamp(merged_at) - timestamp(created) > MARKER_MAX_AGE:
        return f"is over {MARKER_MAX_AGE.days} days older than the merge, so its fast-path marker may have expired"
    combined = get(f"repos/{repo}/commits/{run['head_sha']}/status?per_page=100")
    statuses = combined["statuses"]
    if combined["total_count"] > len(statuses):
        return "has more commit statuses than one page lists, so a fast-path marker cannot be ruled out"
    if any(s["context"] == STATUS_CONTEXT for s in statuses):
        return "took a fast path (docs or records only), so it did not test the whole tree"
    # Legacy artifact marker (see the module docstring).
    listing = get(f"repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100")
    artifacts = listing["artifacts"]
    if listing["total_count"] > len(artifacts):
        return "has more artifacts than one page lists, so a fast-path marker cannot be ruled out"
    if any(a["name"].startswith(MARKER_PREFIX) for a in artifacts):
        return "took a fast path (docs or records only), so it did not test the whole tree"
    return ""


def decide(get, repo: str, sha: str, workflow: str) -> tuple[bool, str]:
    """(tested, reason) for the commit `sha` of `repo`; `get(path)` returns parsed JSON or raises ApiError."""
    try:
        prs = get(f"repos/{repo}/commits/{sha}/pulls")
        merged = [p for p in prs if p.get("merged_at") and p.get("merge_commit_sha") == sha]
        if not merged:
            return False, f"no merged pull request has {sha[:10]} as its merge commit"
        main_tree = tree_of(get, repo, sha)
        why = []
        for pr in merged:
            head = pr["head"]["sha"]
            head_tree = tree_of(get, repo, head)
            if head_tree != main_tree:
                why.append(f"PR #{pr['number']}: tree of {head[:10]} differs from the tree of {sha[:10]}")
                continue
            q = urllib.parse.urlencode({"head_sha": head, "event": "pull_request", "status": "success", "per_page": 100})
            runs = get(f"repos/{repo}/actions/workflows/{workflow}/runs?{q}").get("workflow_runs") or []
            green = [r for r in runs if r.get("head_sha") == head and r.get("event") == "pull_request"
                     and r.get("conclusion") == "success"]
            if green:
                run = max(green, key=lambda r: r.get("run_number", 0))
                reason = not_proof(get, repo, run, pr["merged_at"])
                if reason:
                    why.append(f"PR #{pr['number']}: same tree, but the green run {run['html_url']} {reason}")
                    continue
                return True, (f"tree {main_tree[:10]} of {sha[:10]} is the tree of PR #{pr['number']} head {head[:10]}, "
                              f"which {workflow} passed: {run['html_url']}")
            why.append(f"PR #{pr['number']}: same tree, but no green pull_request run of {workflow} for {head[:10]}")
        return False, "; ".join(why)
    except ApiError as e:
        return False, f"could not tell, running everything: {e}"
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        return False, f"could not tell, running everything: unexpected API answer ({type(e).__name__}: {e})"


def main() -> int:
    event, repo, sha, workflow = (os.environ.get(k, "") for k in ("EVENT", "REPO", "SHA", "WORKFLOW"))
    if event != "push":
        tested, reason = False, f"event is {event or 'unknown'}, not push: everything runs"
    elif not (repo and sha and workflow):
        tested, reason = False, "repo, sha or workflow missing: everything runs"
    else:
        tested, reason = decide(gh_get, repo, sha, workflow)
    reason = " ".join(reason.split())
    print(f"tested={str(tested).lower()}: {reason}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"tested={str(tested).lower()}\nreason={reason}\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            verdict = "skipped (tree already tested)" if tested else "runs in full"
            f.write(f"### Tree already tested: {verdict}\n\n{reason}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
