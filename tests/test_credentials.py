# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""Which secret reaches which Claude step (airia-ci#142).

The Claude CLI prefers an ANTHROPIC_API_KEY it can see over the OAuth token. So no claude-code-action
step may see a key. ANTHROPIC_API_KEY without a number, which many callers still pass, reaches no step at
all: using it would make those callers pay with it after a merge they did not ask for.
What the review does with its keys is in test_api_keys.py.

Run: python3 -m unittest discover -s tests -p test_credentials.py
"""

from __future__ import annotations

import re
import unittest

import yaml
from steps import ROOT, Runner, step

WORKFLOWS = ROOT / ".github/workflows"
REVIEW = WORKFLOWS / "reusable-claude-review.yml"
RESPOND = WORKFLOWS / "reusable-claude-respond.yml"
GATE = WORKFLOWS / "reusable-python-gate.yml"
KEY = "ANTHROPIC_API_KEY"
KEYS = (f"{KEY}_1", f"{KEY}_2", f"{KEY}_3")
UNNUMBERED = re.compile(rf"\b{KEY}\b")
OAUTH = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FALLBACK")
CLAUDE_ACTION = "anthropics/claude-code-action@"


def jobs(path):
    return yaml.safe_load(path.read_text())["jobs"]


class NoActionStepSeesAKey(unittest.TestCase):
    def test_every_claude_code_action_step_gets_an_oauth_token_and_no_key(self):
        expected = {
            (REVIEW, "Run Claude Code Review"):
                "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN || secrets.CLAUDE_CODE_OAUTH_TOKEN_FALLBACK }}",
            (REVIEW, "Run Claude Code Review on the fallback token"): "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN_FALLBACK }}",
            (RESPOND, "Run Claude Code"): "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}",
        }
        found = {(path, s["name"]): s for path in (REVIEW, RESPOND) for job in jobs(path).values()
                 for s in job.get("steps", []) if str(s.get("uses", "")).startswith(CLAUDE_ACTION)}
        self.assertEqual(set(found), set(expected), "every claude-code-action step is pinned here")
        for where, token in expected.items():
            with self.subTest(step=where[1]):
                self.assertEqual(found[where]["with"]["claude_code_oauth_token"], token)
                self.assertNotIn("anthropic", str(found[where]["with"]).lower())
                self.assertNotIn(KEY, str(found[where].get("env", {})))

    def test_the_reviews_keys_reach_only_the_check_and_the_keys_step(self):
        # A job-level env or another step's input would put a key where the CLI prefers it over the OAuth token.
        job = jobs(REVIEW)["claude-review"]
        self.assertNotIn(KEY, str({k: v for k, v in job.items() if k != "steps"}))
        self.assertEqual([s["name"] for s in job["steps"] if f"secrets.{KEY}" in str(s)],
                         ["Require the Claude credential", "Run Claude Code Review on the API keys"])

    def test_the_unnumbered_key_is_accepted_and_used_nowhere(self):
        self.assertRegex("${{ secrets.ANTHROPIC_API_KEY }}", UNNUMBERED)
        self.assertNotRegex("${{ secrets.ANTHROPIC_API_KEY_1 }}", UNNUMBERED)
        for path in (REVIEW, RESPOND, GATE):
            with self.subTest(file=path.name):
                self.assertIs(yaml.safe_load(path.read_text())[True]["workflow_call"]["secrets"][KEY]["required"], False)
                self.assertNotRegex(str(jobs(path)), UNNUMBERED)
        self.assertNotIn(KEY, str(jobs(RESPOND)))


class TheContract(unittest.TestCase):
    def test_the_review_and_the_gate_declare_every_credential_optional_and_the_gate_forwards_them_all(self):
        for path in (REVIEW, GATE):
            secrets = yaml.safe_load(path.read_text())[True]["workflow_call"]["secrets"]
            self.assertEqual([k for k in secrets if k != KEY], [*KEYS, *OAUTH], "declared in the order they are tried")
            self.assertEqual({s["required"] for s in secrets.values()}, {False})
        self.assertEqual(jobs(GATE)["claude-review"]["secrets"], {k: f"${{{{ secrets.{k} }}}}" for k in (*KEYS, *OAUTH)})

    def test_this_repositorys_callers_pass_the_oauth_token(self):
        for name in ("self-test.yml", "claude.yml"):
            with self.subTest(file=name):
                self.assertIn("CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}", (WORKFLOWS / name).read_text())


class TheCredentialCheck(unittest.TestCase):
    STEP = "Require the Claude credential"

    def test_the_responder_needs_the_token_and_the_review_any_credential(self):
        self.assertEqual(step(RESPOND, self.STEP)["env"], {"HAS_CLAUDE_TOKEN": "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN != '' }}"})
        self.assertEqual(step(REVIEW, self.STEP)["env"], {
            "HAS_API_KEY": "${{ (" + " || ".join(f"secrets.{k}" for k in KEYS) + ") != '' }}",
            "HAS_CLAUDE_TOKEN": "${{ (" + " || ".join(f"secrets.{k}" for k in OAUTH) + ") != '' }}"})

    def test_none_fails_naming_the_fix(self):
        for path in (REVIEW, RESPOND):
            with self.subTest(file=path.name):
                p = Runner(self).run(path, self.STEP, HAS_CLAUDE_TOKEN="false", HAS_API_KEY="false")
                self.assertEqual(p.returncode, 1)
                self.assertIn("::error title=No Claude credential::", p.stdout)
                self.assertIn("gh secret set CLAUDE_CODE_OAUTH_TOKEN -R o/r", p.stdout)

    def test_the_token_passes(self):
        for path in (REVIEW, RESPOND):
            with self.subTest(file=path.name):
                self.assertEqual(Runner(self).run(path, self.STEP, HAS_CLAUDE_TOKEN="true", HAS_API_KEY="false").returncode, 0)

    def test_a_key_alone_is_enough_for_the_review_and_the_keys_step_is_told(self):
        r = Runner(self)
        self.assertEqual(r.run(REVIEW, self.STEP, HAS_CLAUDE_TOKEN="false", HAS_API_KEY="true").returncode, 0)
        self.assertEqual(r.outputs(), {"api-keys": "true"})


if __name__ == "__main__":
    unittest.main()
