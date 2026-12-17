# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""runners/ci-impact-report.py: which jobs count as self-hosted.

What these tests hold, and why it matters: the report splits billable (hosted) minutes from
self-hosted ones, so a pool job must count as self-hosted whichever pool label it asked for
(`pool` after the rename, `thor` before it) and a hosted job must not.

The script does its API work at import, so only `selfhosted` is loaded from its source.

Run: python3 -m unittest tests.test_ci_impact_report
"""

from __future__ import annotations

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_tree = ast.parse((ROOT / "runners/ci-impact-report.py").read_text())
_fn = next(n for n in _tree.body if isinstance(n, ast.FunctionDef) and n.name == "selfhosted")
_ns: dict = {}
exec(compile(ast.Module(body=[_fn], type_ignores=[]), "ci-impact-report.py", "exec"), _ns)
selfhosted = _ns["selfhosted"]


class SelfHosted(unittest.TestCase):
    def test_pool_label_alone_is_self_hosted(self):
        self.assertTrue(selfhosted({"labels": ["pool"], "runner_name": "orlando-3"}))

    def test_thor_label_alone_is_self_hosted(self):
        self.assertTrue(selfhosted({"labels": ["thor"], "runner_name": "orlando-3"}))

    def test_thor_runner_name_without_labels_is_self_hosted(self):
        self.assertTrue(selfhosted({"labels": [], "runner_name": "thor-org-1"}))

    def test_hosted_job_is_not_self_hosted(self):
        self.assertFalse(selfhosted({"labels": ["ubuntu-latest"], "runner_name": "GitHub Actions 12"}))


if __name__ == "__main__":
    unittest.main()
