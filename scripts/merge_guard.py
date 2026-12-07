# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""The merge guard: a PR merges only when every rule below holds.

    python3 scripts/merge_guard.py --repo OWNER/NAME --pr N [--merge [--method squash]]

Exits 0 when all hold, 1 after printing every reason one is refused, 2 when a
lookup failed (never the same as "ok"). With `--merge` the guard merges, by
`gh api -X PUT repos/O/R/pulls/N/merge -f merge_method=... -f sha=<head>`, only
after all pass, and the `sha` pins the merge to the head it checked.

  a. The PR is open, not a draft, and mergeable.
  b. Every check run and status on the head is success, skipped or neutral
     (none pending), and a check whose name contains `claude-review` exists and
     succeeded.
  c. The bot's latest review (`Automatic review of `<sha>``) is for the head.
  d. That review's summary lists no blocker, major or critical finding. A reply
     does not answer one: the next review has to drop it.
  e. Every other finding it lists has a reply from a person in its thread, or an
     issue comment that starts a line with its id (`F1: ...`), posted AFTER that review. A reply that
     predates a re-raise does not count, and a resolved thread is not a reply
     (an agent can resolve its own): this is stricter than findings.py, which
     counts a resolved thread as answered.

There is no allowance for an unreviewed head: a head without the bot's review
fails rule c, and one whose review was held (the review job fails when a gate is
not green) fails rule b as well. The review has no round cap (Andrea, 2026-12-07).

No model runs here. Why it exists: PRs merged seconds after a review that still
listed a finding nobody had read (AIRIA-process#1086, Second-Memory-System#240).
What it cannot see is whether the reply is true; the replies are still the
author's word, now at least after the review they answer.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime

from findings import MARKER, LookupFailed, gh_json

BLOCKING = ("blocker", "major", "critical")
PASSING = ("success", "skipped", "neutral")
REVIEW = re.compile(r"^Automatic review of `([0-9a-f]{7,40})`")
RUN = re.compile(r"/actions/runs/(\d+)")
LISTED = re.compile(r"^- \*\*(\S+?)\*\* \((\w+)\)(.*)$", re.M)
COMMENT_LINK = re.compile(r"#discussion_r(\d+)")


def when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def is_bot(user: dict | None) -> bool:
    return (user or {}).get("type") == "Bot" or ((user or {}).get("login") or "").endswith("[bot]")


def flat(pages: list) -> list:
    return [x for page in pages for x in page]


def check_rules(repo: str, pr: int) -> tuple[list[str], str]:
    """Every reason the PR is refused, and the head it was judged on."""
    reasons: list[str] = []
    info = gh_json(f"repos/{repo}/pulls/{pr}")[0]
    head = info["head"]["sha"]
    reasons += rule_a(info)
    reasons += rule_b(repo, head)
    reviews = [r for r in flat(gh_json(f"repos/{repo}/pulls/{pr}/reviews"))
               if is_bot(r.get("user")) and REVIEW.match(r.get("body") or "")]
    if not reviews:
        return reasons + ["c: the bot has not reviewed this PR"], head
    latest = max(reviews, key=lambda r: when(r["submitted_at"]))
    reviewed = REVIEW.match(latest["body"]).group(1)
    if not head.startswith(reviewed):
        reasons.append(f"c: the latest review is of {reviewed}, the head is {head[:7]}")
    reasons += rules_d_e(repo, pr, latest)
    return reasons, head


def rule_a(info: dict) -> list[str]:
    if info["state"] != "open":
        return [f"a: the PR is {'merged' if info.get('merged') else info['state']}"]
    reasons = []
    if info.get("draft"):
        reasons.append("a: the PR is a draft")
    if info.get("mergeable") is not True:
        reasons.append(f"a: the PR is not mergeable (mergeable={info.get('mergeable')}, state {info.get('mergeable_state')})")
    return reasons


def rule_b(repo: str, head: str) -> list[str]:
    runs = [r for page in gh_json(f"repos/{repo}/commits/{head}/check-runs") for r in page["check_runs"]]
    statuses = gh_json(f"repos/{repo}/commits/{head}/status")[0].get("statuses") or []
    seen = [(r["name"], r["conclusion"] if r["status"] == "completed" else r["status"]) for r in runs]
    seen += [(s["context"], s["state"]) for s in statuses]
    reasons = [f"b: {name} is {state}" for name, state in seen if state not in PASSING]
    if not any("claude-review" in name and state == "success" for name, state in seen):
        reasons.append("b: no claude-review check has succeeded on the head")
    return reasons


def rules_d_e(repo: str, pr: int, review: dict) -> list[str]:
    run = RUN.search(review["body"])
    issue_comments = flat(gh_json(f"repos/{repo}/issues/{pr}/comments"))
    summary = next((c for c in issue_comments if is_bot(c.get("user")) and run and f"/actions/runs/{run.group(1)})" in c["body"]
                    and "Automatic review by" in c["body"]), None)
    if summary is None:
        return ["d: the latest review has no summary comment to read its findings from"]
    posted = when(review["submitted_at"])
    listed = [(m.group(1), m.group(2).lower(), m.group(3)) for m in LISTED.finditer(summary["body"])]
    reasons = [f"d: the latest review lists {fid} ({sev}); a reply is not enough, the next review must drop it"
               for fid, sev, _ in listed if sev in BLOCKING]
    comments = flat(gh_json(f"repos/{repo}/pulls/{pr}/comments"))
    for fid, sev, rest in listed:
        if sev not in BLOCKING and not answered(fid, rest, comments, issue_comments, posted):
            reasons.append(f"e: {fid} ({sev}) has no reply from a person after the latest review ({review['submitted_at']})")
    return reasons


def answered(fid: str, rest: str, comments: list, issue_comments: list, posted: datetime) -> bool:
    link = COMMENT_LINK.search(rest)
    root = int(link.group(1)) if link else None
    if root is None:
        marked = [c for c in comments if is_bot(c.get("user")) and (m := MARKER.search(c.get("body") or "")) and m.group(1) == fid]
        root = max(marked, key=lambda c: when(c["created_at"]))["id"] if marked else None
    by_person = [c for c in comments if not is_bot(c.get("user")) and c.get("in_reply_to_id") == root and root is not None]
    named = [c for c in issue_comments if not is_bot(c.get("user")) and re.search(rf"^[\s>*_-]*{re.escape(fid)}\b", c["body"] or "", re.M)]
    return any(when(c["created_at"]) > posted for c in by_person + named)


def merge(repo: str, pr: int, head: str, method: str) -> None:
    p = subprocess.run(["gh", "api", "-X", "PUT", f"repos/{repo}/pulls/{pr}/merge", "-f", f"merge_method={method}",
                        "-f", f"sha={head}"], capture_output=True, text=True, check=False)
    if p.returncode:
        raise LookupFailed(f"the merge call failed: {p.stderr.strip() or p.stdout.strip()}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="OWNER/NAME")
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--merge", action="store_true", help="merge when every rule holds")
    ap.add_argument("--method", default="squash", choices=("squash", "merge", "rebase"))
    args = ap.parse_args(argv)
    try:
        reasons, head = check_rules(args.repo, args.pr)
        if reasons:
            for r in reasons:
                print(f"refused: {r}")
            return 1
        print(f"ok: {args.repo}#{args.pr} passes every rule on {head[:7]}")
        if args.merge:
            merge(args.repo, args.pr, head, args.method)
            print(f"merged {args.repo}#{args.pr} ({args.method}) at {head[:7]}")
    except LookupFailed as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
