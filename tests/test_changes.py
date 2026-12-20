# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""The `changes` action says `code=false` only when every changed path is one a lane audited as skippable (airia-ci#170).

A wrong `false` skips a lane's tests on a change that needed them, so each unclear case is pinned to `true`.
The shipped action step and its script run against a fake `gh`.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import unittest

import yaml
from steps import ROOT, Runner

ACTION = ROOT / ".github/actions/changes/action.yml"
SCRIPT = ROOT / ".github/actions/changes/changes.sh"
STEP = "Classify the changed paths"
FILES = r"repos/o/r/pulls/7/files"
DOCS = "*.md\ndocs/**"
# A records-aware lane lists the record paths it audited. `.md` records need no line (airia-ci#124), so these are JSON.
RECORDS = "docs/** .airia/memory/task/*.json .airia/memory/issue/*.json"

# The files that are docs with no list set (airia-ci#124), and their near misses; reusable-python-gate runs the same table.
ALWAYS_DOCS = [
    [".airia/memory/x.md"],
    ["README.MD", "a.Md"],
    [".github/claude-review.md", "tests/data/case.md", ".airia/memory/plan/P-1.md"],
    [".experiment/events/a.jsonl"],
    [".experiment/events/a.jsonl", ".airia/memory/x.md"],
    ["sub/dir/.experiment/events/x.jsonl"],
]
NOT_DOCS = [
    [".airia/memory/x.md", "src/a.py"],
    [".airia/memory/x.md", ".airia/memory/y.json"],
    [".experiment/other.json"],
    [".experiment/events/a.jsonl", "src/a.py"],
    [".experiment/events/sub/a.jsonl"],
    [".experiment/events/a.json"],
    [".experiment/events/a.JSONL"],
    [".experiment/a.jsonl"],
    ["events/a.jsonl"],
    ["x.experiment/events/a.jsonl"],
    ["x.md/a.py"],
    ["notes.mdx"],
]


def listing(*names, renamed=None):
    out = [{"filename": n} for n in names]
    if renamed:
        out += [{"filename": new, "previous_filename": old} for old, new in renamed]
    return out


class Changes(unittest.TestCase):
    def classify(self, files=None, skip=DOCS, event="pull_request", api=None, **env):
        r = Runner(self, [[FILES, api or {"json": files}]])
        p = r.script(SCRIPT, EVENT=event, REPO="o/r", PR_NUMBER="7", SKIP_PATHS=skip, **env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.last_scope = r.outputs()["scope"]
        return r.outputs()["code"], r.summary.read_text(), r

    def code(self, files, **kw):
        return self.classify(files, **kw)[0]

    def scope(self, files, skip="", **env):
        self.classify(files, skip=skip, **env)
        return self.last_scope

    def test_a_modified_only_path_skips_an_edit_but_not_an_add_a_delete_or_a_rename(self):
        # AIRIA-process's rule (airia-ci#175): an M edit of a task record is skippable, anything else is code.
        mod = {"MODIFIED_SKIP_PATHS": ".airia/memory/task/*.json"}
        path = ".airia/memory/task/T-1.json"
        for status, want in (("modified", "none"), ("added", "all"), ("removed", "all"), ("renamed", "all")):
            with self.subTest(status=status):
                self.assertEqual(self.scope([{"filename": path, "status": status}], **mod), want)
        renamed = [{"filename": ".airia/memory/task/T-2.json", "previous_filename": path, "status": "renamed"}]
        self.assertEqual(self.scope(renamed, **mod), "all")
        self.assertEqual(self.scope([{"filename": path}], **mod), "all", "no status: code")

    def test_a_modified_only_path_beside_a_skip_path_is_none_and_beside_code_is_all(self):
        mod = {"MODIFIED_SKIP_PATHS": ".airia/memory/task/*.json"}
        edit = {"filename": ".airia/memory/task/T-1.json", "status": "modified"}
        self.assertEqual(self.scope([edit, {"filename": "README.md", "status": "added"}], skip="*.md", **mod), "none")
        self.assertEqual(self.scope([edit, {"filename": "src/app.py", "status": "modified"}], skip="*.md", **mod), "all")

    def test_records_scope_needs_every_path_skippable_or_a_record_and_one_record(self):
        rec = {"RECORDS_PATHS": "stories/**"}
        for names, skip, want, code in (
            (["stories/a.yaml"], "docs/**", "records", "true"),
            (["stories/a.yaml", "docs/x.md"], "docs/**", "records", "true"),
            (["docs/x.png"], "docs/**", "none", "false"),
            (["stories/a.yaml", "src/app.py"], "docs/**", "all", "true"),
            (["other/a.yaml"], "docs/**", "all", "true"),
        ):
            with self.subTest(names=names):
                got_code = self.classify(listing(*names), skip=skip, **rec)[0]
                self.assertEqual((self.last_scope, got_code), (want, code))

    def test_records_alone_without_skip_paths_is_still_records(self):
        self.assertEqual(self.scope(listing("stories/a.yaml"), skip="", RECORDS_PATHS="stories/**"), "records")

    def test_md_files_and_event_logs_are_docs_with_no_list_set(self):
        # airia-ci#124: unconditional, so a lane that names no path at all still gets the fast path for these.
        for names in ALWAYS_DOCS:
            with self.subTest(names=names):
                code = self.classify(listing(*names), skip="")[0]
                self.assertEqual((self.last_scope, code), ("none", "false"))
        for names in NOT_DOCS:
            with self.subTest(names=names):
                code = self.classify(listing(*names), skip="")[0]
                self.assertEqual((self.last_scope, code), ("all", "true"))

    def test_docs_files_beat_records_paths_and_the_modified_only_rule(self):
        rec = {"RECORDS_PATHS": ".airia/** .experiment/**"}
        self.assertEqual(self.scope(listing(".airia/memory/x.md", ".experiment/events/a.jsonl"), **rec), "none")
        self.assertEqual(self.scope(listing(".airia/memory/x.md", ".airia/y.json"), **rec), "records")
        mod = {"MODIFIED_SKIP_PATHS": ".airia/**"}
        self.assertEqual(self.scope([{"filename": ".airia/memory/x.md", "status": "added"}], **mod), "none")

    def test_every_other_case_has_scope_all(self):
        for event in ("push", "merge_group"):
            self.assertEqual(self.scope(listing("README.md"), event=event, skip="*.md", RECORDS_PATHS="x/**"), "all")
        self.assertEqual(self.scope(listing("README.md"), skip="*.md", RECORDS_PATHS=":(nosuchmagic)x"), "all")
        self.assertEqual(self.scope(None, skip="*.md", RECORDS_PATHS="x/**", api={"stderr": "HTTP 502", "exit": 1}), "all")
        self.assertEqual(self.scope([], skip="*.md", RECORDS_PATHS="x/**"), "all")

    def test_docs_only_is_not_code(self):
        code, summary, r = self.classify(listing("README.md", "docs/a/b.png", "HOWTO.md"))
        self.assertEqual(code, "false")
        self.assertIn("all 3 changed paths are docs", summary)
        self.assertEqual(len(r.summary.read_text().splitlines()), 1, "one summary line")

    def test_a_record_table(self):
        # The lane lists the records it audited as unread by its tests: only those are skippable.
        table = [
            ([".airia/memory/task/T-1.json"], "false"),
            ([".airia/memory/issue/I-1.json", "docs/x.md"], "false"),
            ([".airia/memory/plan/P-1.json"], "true"),  # a record kind the lane did not list
            ([".airia/config/settings.json"], "true"),
            ([".airia/memory/task/T-1.json", "src/app.py"], "true"),
        ]
        for names, want in table:
            with self.subTest(names=names):
                self.assertEqual(self.code(listing(*names), skip=RECORDS), want)

    def test_a_mixed_change_is_code_and_the_summary_counts_the_match(self):
        code, summary, _ = self.classify(listing("README.md", "src/app.py"))
        self.assertEqual(code, "true")
        self.assertIn("1 of 2 changed paths are docs or match", summary)

    def test_a_rename_counts_both_sides(self):
        # A code file renamed to .md: its new path is docs, its old one is not.
        self.assertEqual(self.code(listing(renamed=[("src/app.py", "docs/app.md")])), "true")
        self.assertEqual(self.code(listing(renamed=[("docs/a.md", "docs/b.md")])), "false")

    def test_a_pattern_is_a_git_pathspec(self):
        # `*` crosses `/` by default and `:(glob)` stops at it, as in reusable-python-gate's docs-paths.
        files = listing("a/b/c.txt")
        self.assertEqual(self.code(files, skip="*.txt"), "false")
        self.assertEqual(self.code(files, skip=":(glob)*.txt"), "true")
        self.assertEqual(self.code(files, skip=":(glob)**/*.txt"), "false")
        self.assertEqual(self.code(files, skip="a"), "false", "a directory covers what is under it")

    def test_3000_files_is_code_because_the_api_stops_there(self):
        self.assertEqual(self.code(listing(*[f"docs/{i}.md" for i in range(3000)])), "true")
        self.assertEqual(self.code(listing(*[f"docs/{i}.md" for i in range(2999)])), "false")

    def test_a_failed_read_is_code(self):
        code, summary, _ = self.classify(api={"stderr": "HTTP 502", "exit": 1})
        self.assertEqual(code, "true")
        self.assertIn("could not be read", summary)

    def test_an_empty_list_is_code(self):
        self.assertEqual(self.code([]), "true")
        self.assertEqual(self.classify(api={"text": ""})[0], "true")

    def test_an_empty_skip_paths_still_reads_the_list_and_skips_only_the_docs_files(self):
        for skip in ("", "  \n ", None):
            for name, want in (("README.md", "false"), ("data.txt", "true")):
                with self.subTest(skip=skip, name=name):
                    r = Runner(self, [[FILES, {"json": listing(name)}]])
                    env = {} if skip is None else {"SKIP_PATHS": skip}
                    r.script(SCRIPT, EVENT="pull_request", REPO="o/r", PR_NUMBER="7", **env)
                    self.assertEqual(r.outputs()["code"], want)
                    self.assertEqual(len(r.calls()), 1)

    def test_other_events_are_code(self):
        for event in ("push", "merge_group", "workflow_dispatch", "schedule", ""):
            with self.subTest(event=event):
                code, _, r = self.classify(listing("README.md"), event=event)
                self.assertEqual(code, "true")
                self.assertEqual(r.calls(), [])

    def test_a_missing_pull_request_number_is_code(self):
        r = Runner(self, [[FILES, {"json": listing("README.md")}]])
        r.script(SCRIPT, EVENT="pull_request", REPO="o/r", PR_NUMBER="", SKIP_PATHS=DOCS)
        self.assertEqual(r.outputs()["code"], "true")

    def test_a_pattern_git_refuses_is_code(self):
        self.assertEqual(self.code(listing("README.md"), skip=":(nosuchmagic)x"), "true")

    def test_an_unreadable_listing_is_code(self):
        self.assertEqual(self.classify(api={"text": "not json\n"})[0], "true")

    def test_awkward_paths_are_code_not_a_wrong_false(self):
        for name in ("docs/a\nb.md", "docs/a\rb.md"):
            with self.subTest(name=repr(name)):
                self.assertEqual(self.code(listing(name)), "true")

    def test_a_file_that_becomes_a_directory_is_code(self):
        self.assertEqual(self.code(listing("docs", "docs/x.md")), "true")

    def test_two_pages_are_read(self):
        # `--paginate` is passed, so GitHub's own paging reaches the filter.
        _, _, r = self.classify(listing("README.md"))
        (call,) = r.calls()
        self.assertEqual(call["args"][:3], ["api", "--paginate", "repos/o/r/pulls/7/files"])

    def test_the_shipped_step_hands_the_action_inputs_to_the_script(self):
        # The step in action.yml is what runs on GitHub: it must pass every input the script reads.
        step = yaml.safe_load(ACTION.read_text())["runs"]["steps"][0]
        self.assertEqual(set(step["env"]), {"EVENT", "REPO", "PR_NUMBER", "SKIP_PATHS", "MODIFIED_SKIP_PATHS",
                                           "RECORDS_PATHS", "GH_TOKEN"})
        self.assertEqual(step["env"]["RECORDS_PATHS"], "${{ inputs.records-paths }}")
        self.assertEqual(step["env"]["MODIFIED_SKIP_PATHS"], "${{ inputs.modified-skip-paths }}")
        outputs = yaml.safe_load(ACTION.read_text())["outputs"]
        # A fast path is published only with an uploaded marker; otherwise everything runs (airia-ci#204).
        posted = "steps.marker.outcome == 'success'"
        self.assertEqual(outputs["scope"]["value"], f"${{{{ {posted} && steps.classify.outputs.scope || 'all' }}}}")
        self.assertEqual(outputs["code"]["value"], f"${{{{ {posted} && steps.classify.outputs.code || 'true' }}}}")
        self.assertEqual(step["env"]["GH_TOKEN"], "${{ inputs.github-token }}")
        self.assertEqual(yaml.safe_load(ACTION.read_text())["inputs"]["github-token"]["default"], "${{ github.token }}")
        r = Runner(self, [[FILES, {"json": listing("docs/a.md")}]])
        p = r.run(ACTION, STEP, EVENT="pull_request", REPO="o/r", PR_NUMBER="7", SKIP_PATHS=DOCS)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(r.outputs()["code"], "false")

    def test_a_fast_path_run_posts_a_status_on_the_pr_head_and_a_full_run_does_not(self):
        # tree-tested reads the status (airia-ci#204): without it a docs-only run would count as a tested tree.
        _, marker = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
        self.assertEqual(marker["if"], "steps.classify.outputs.scope != 'all'")
        self.assertIs(marker["continue-on-error"], True)
        self.assertEqual(marker["env"]["HEAD_SHA"], "${{ github.event.pull_request.head.sha }}")
        self.assertEqual(marker["env"]["GH_TOKEN"], "${{ inputs.github-token }}")
        r = Runner(self, [["statuses/" + "b" * 40, {"json": {}}]])
        p = r.run(ACTION, "Mark the run as a fast-path run", REPO="o/r", HEAD_SHA="b" * 40, SCOPE="records")
        self.assertEqual(p.returncode, 0, p.stderr)
        (args,) = [c["args"] for c in r.calls()]
        self.assertEqual(args[:3], ["api", "-X", "POST"])
        self.assertEqual(args[3], "repos/o/r/statuses/" + "b" * 40)
        self.assertIn("context=airia-ci/fast-path", args)
        self.assertIn("state=success", args)
        self.assertTrue(any("records" in a for a in args))

    def test_a_status_that_cannot_be_posted_fails_the_step_so_the_outputs_run_everything(self):
        r = Runner(self, [["statuses/", {"stderr": "HTTP 403", "exit": 1}]])
        p = r.run(ACTION, "Mark the run as a fast-path run", REPO="o/r", HEAD_SHA="b" * 40, SCOPE="none")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
