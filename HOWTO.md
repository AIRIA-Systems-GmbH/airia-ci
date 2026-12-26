<!--
SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
SPDX-License-Identifier: Apache-2.0
-->

# Using airia-ci in your repository

## Quick start: adopt the standard in a Python repository

airia-ci is a Python repository's whole merge gate (lint, types, tests at the coverage floor, licences, vulnerabilities, secrets, workflow security), then the Claude review: not only the review. Follow these steps in order, from the root of the repository's checkout, logged in with `gh`, with `uv` installed. Each one is a command or a check you can run.

1. **Run `init.py`:**

   ```bash
   python3 <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/scripts/init.py -H 'Accept: application/vnd.github.raw')
   ```

   It writes `.github/workflows/ci.yml` (the gate: it calls [`reusable-python-gate.yml`](.github/workflows/reusable-python-gate.yml), which runs the review too), `.github/workflows/claude.yml` (`@claude`) and `.github/claude-review.md` (your review rules); adds the standard's blocks to `pyproject.toml`; sets the `CLAUDE_CODE_OAUTH_TOKEN` secret; and offers the ruleset. It never overwrites a file, a table or a dependency it finds, and says so for each. It writes `ci.yml` only when no workflow runs on `pull_request`: if one does, it is not the standard (init.py says so in its last lines), so delete it, or move its other jobs into `ci.yml` through [`extra-jobs`](#extend-it), and run init.py again. It commits nothing, and ends with the steps below, numbered.

   **Which runner:** The CI pool (`[self-hosted, linux, x64, pool]`, the default) serves only AIRIA-Systems-GmbH's private repositories. A public repository, and any repository outside the organization (every `tumma72/*` one, private or not), passes `runner: '["ubuntu-24.04"]'` (GitHub's runners; a private repository spends its owner's Actions minutes), unless it has a self-hosted runner of its own registered with those four labels, as `tumma72/CryptoStudio` does. For init.py that is `--runner '["ubuntu-24.04"]'`; it writes the value into `ci.yml` and `claude.yml`.
2. **Bring the repository up to the standard.** `pyproject.toml` needs the blocks of [`templates/python/pyproject.toml`](templates/python/pyproject.toml): `[tool.ruff]`, `[tool.pyright]`, `[tool.pytest.ini_options]` with `--cov=<package>` and `-n auto`, `[tool.coverage]` and the dev group with ruff, pyright, pytest, pytest-cov, pytest-xdist and coverage at the [pins](pins.toml). init.py added the missing ones; compare the ones it kept with the template yourself. Then:
   - `uv lock`, and commit `uv.lock` (the gate runs `uv sync --locked`);
   - commit `.python-version`, one of `pins.toml`'s `[python] allowed`;
   - `uv run ruff format .`;
   - give every file REUSE licence information, until `uvx reuse@<pin> lint` passes;
   - hold the [ruff floor](#ruff-the-floor-and-the-suppression-baseline): the first time, run step 3's command with `--onboard`. It runs `ruff check --fix`, `ruff format` and `ruff check --add-noqa`, then records the remaining suppressions in `.airia/ruff-baseline.json`, which may only fall from then on. Until **2026-10-22** (UTC) a narrowed floor or a risen count is only a warning, in the lint job's log and summary; from that day on it fails the lint job;
   - pin every action in `.github/` to a commit SHA (only `AIRIA-Systems-GmbH/airia-ci/*` follows a branch, `@main`).
3. **Run the gate's lint and test jobs locally,** with the gate's commands and your locked tools, pytest on at most 4 workers (`AIRIA_XDIST_WORKERS`):

   ```bash
   bash <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/python/ci-local.sh -H 'Accept: application/vnd.github.raw')
   ```

   Repeat until it ends with `lint and test pass as the gate runs them`. The `security` job runs in CI; its commands are under [What runs](#what-runs).
4. **Open a pull request and merge it green.** Install the [Claude GitHub App](https://github.com/apps/claude) on the repository if it is not, commit on a branch and open the PR. It merges when `ci / gate` and `ci / claude-review / claude-review` succeed.
5. **Protect the branch:**

   ```bash
   python3 <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/scripts/init.py -H 'Accept: application/vnd.github.raw') protect
   ```

   It writes the standard ruleset with those two checks required. GitHub refuses rulesets on a private repository of a Free-plan organization or personal account (AIRIA-Systems-GmbH is on Team and `tumma72` on Pro, so both can), and init.py says so: upgrade to Team (organization) or Pro (personal), make the repository public, or leave it unprotected and say so in its README. The gate then still runs and reports, but nothing stops a merge past it.

**What the gate enforces, and what you may change:**

- Always enforced: every gate under [What runs](#what-runs), at the tool versions in [`pins.toml`](pins.toml) (you may lock newer, never older), coverage of your `--cov` package at 90 % or more, and the Claude review.
- Yours to change: the pyright settings and the pytest options of the template, as long as `--cov=<package>` stays in `addopts`; ruff's rules only upward (the template's `select` is the [floor](#ruff-the-floor-and-the-suppression-baseline)).
- Yours to add: a higher floor, more Pythons, your own jobs, review rules and more paths for the docs-only fast path (`.md` files and experiment event logs take it already), through the inputs under [Extend it](#extend-it).
- Never yours to weaken: the coverage floor, the ruff floor, the `# noqa` baseline, a gate, the type checker, a pin or the ruleset ([May add, may not weaken](#may-add-may-not-weaken)); the weekly conformance scan counts it in its run summary.
- Not a Python repository: only the review applies, so run step 1, open the PR and stop ([Wire a repository](#wire-a-repository)).

### Ruff: the floor and the suppression baseline

Andrea's ruling (2026-10-15): the floor, with a ratchet. The gate's lint job enforces both, through `toolchain.py ruff`. `ci-local.sh` runs the same check.

- **The floor** is the `select` of [`templates/python/pyproject.toml`](templates/python/pyproject.toml): E, W, F, I, B, C4, UP and SIM, without E501 (the width is `ruff format`'s job). Every ruff configuration in the repository must enable every rule that select enables, as ruff itself resolves them. That covers the root `pyproject.toml`, every tracked `pyproject.toml` with `[tool.ruff]`, and every `ruff.toml`, except those under test directories. **Extending is free:** `extend-select`, or a `select` that adds `RUF`, `S` or `ALL`. **Narrowing is refused:** a narrower `select`; no `select` at all, which means ruff's default set, a different one in every ruff release; or an `ignore`/`extend-ignore` of a floor rule.
- **Per-file ignores** _(proposed, pending Andrea)_. A `per-file-ignores` entry may switch floor rules off only for test paths: `tests/`, `test/`, `conftest.py`, `test_*.py` and `*_test.py`. Tests legitimately import after a `sys.path` change (E402) and re-import fixtures (F401, F811). Anywhere else, mark the line `# noqa: <rule>`, so the baseline below counts it. For `__init__.py` re-exports, `import x as x` or `__all__` satisfies F401 without a suppression.
- **Ruff skips `migrations/`** (Andrea, 2026-10-20: "all /migrations/ should be left out"). It is mostly generated code (Django's `makemigrations`), so the gate and `ci-local.sh` run ruff with `--extend-exclude migrations --force-exclude`. That skips every directory named `migrations`, whole, including hand-written files in it such as Alembic's `env.py`: no finding, no format check and no `# noqa` count there, and a `per-file-ignores` entry for a migrations path is allowed. The type checker and the tests still cover it.
- **The baseline.** `.airia/ruff-baseline.json` records the `# noqa` suppressions per rule: what ruff finds with `--ignore-noqa`, minus what it finds without. A rule suppressed more often than its baseline fails the lint job, so fix the finding instead of adding a `# noqa`. A count below its baseline passes, with a notice that it can fall: `ci-local.sh --write-baseline` lowers it, and you commit the file. With no baseline file, suppressions are only warned about, until you record one.
- **What is not machine-checked.** Raising the baseline by hand is visible in the PR's diff, and the review reads it. The gate compares counts with the file, not with the base branch. `exclude`/`extend-exclude`, and the gate's `paths` input, also narrow what ruff reads, and the floor does not check them yet.

**Onboarding a repository with many findings,** once, in its adoption PR:

```bash
bash <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/python/ci-local.sh -H 'Accept: application/vnd.github.raw') --onboard
```

It runs `ruff check --fix` (the safe fixes), `ruff format`, `ruff check --add-noqa` (it marks every remaining finding in place), then writes `.airia/ruff-baseline.json` and runs the gate's lint and test. Commit the result. From then on, the count only falls. `ci-local.sh` fetches the check from airia-ci's `main`, as it fetches itself, so a laptop runs the same check as the gate.

Measured on 2026-10-15, ruff 0.17.0, each repository's default branch:

| Repository | Floor today | Findings under the floor (safe fixes) |
|---|---|---|
| CookieGusto | holds | 1 (0) |
| Portfolio-Dashboard | refused: no W, C4; ignores UP036, SIM108 | 10 (1) |
| CryptoStudio | refused: no W, C4 | 81 (22) |
| AIRIA-process | refused: no SIM | 202 (91) |
| AIRIA-DevTools | refused: no explicit select | 462 (330) |
| AIRIA-SiteBuilder | refused: narrow select | 620 (199) |
| AIRIA-framework | refused: no explicit select (root and every package) | 964 (700) |

**The cut-over: 2026-10-22 (UTC).** Andrea's choice (2026-10-15): the floor and the baseline reach every caller first as warnings, for one week. Until `pins.toml`'s `[standard] ruff-floor-error-from` day, a narrowed floor or a count above the baseline is a `::warning` annotation and a section in the lint job's summary that names each gap and the onboarding command, and the job stays green. From that day on, in UTC, it fails the lint job. To fail earlier, which is what keeps an onboarded repository on the floor, add to the root `pyproject.toml`:

```toml
[tool.airia]
ruff-floor = "error"
```

`"error"` is its only value: no repository can stay on warnings past the cut-over.

### Debt baseline: a dated exception that only shrinks

A repository that cannot yet meet the standard (90 % coverage, no failing test, no type error) may carry the gap for a limited time. The standard does not move for anyone else; the repository holds a dated exception to it. The design and its rulings are in [`design/gate-debt-ratchet.md`](design/gate-debt-ratchet.md). It is the ruff baseline's shape (committed figures that may only fall), with an expiry and a stricter check.

Set `debt-ratchet: true` on the gate call and commit `.airia/debt-baseline.json`; every section is optional, and an absent one means the standard for that gate:

```json
{
  "version": 1,
  "set": "2026-11-06",
  "expires": "2027-02-04",
  "tests": {"failing": ["tests/test_a.py::test_x"]},
  "types": {"pyright": {"reportArgumentType": 31}},
  "coverage": {"floor": 41}
}
```

- **Tests** are failing node ids, not a count: every id that fails (or errors) must be in `tests.failing`, so a new failure cannot hide behind a fixed one. **Types** are pyright errors per rule (a rule absent counts 0; `type-checker: mypy-strict` with a `types` section fails). **Coverage** is a floor in `[0, 100]` that replaces 90 while the file is valid; the `coverage-floor` input stays refused under 90.
- **It only shrinks.** On a pull request the lint job compares the file with the base branch's copy and fails on a raised count, a new test id, a lower coverage floor, or a later `set` or `expires`. No input, label or comment raises a figure.
- **It expires.** `expires` is at most 90 days after `set`, with no renewal. Within 14 days the lint job warns; after the day the baselined sections are ignored and the standard applies, so the job is red until the repository meets it. An extension is a ruling in an airia-ci issue and a change to the gate, never a consumer edit.
- **A malformed file fails loud.** A missing file, bad JSON, an unknown key, a wrong type, a bad or reversed date, a horizon over 90 days, a negative count, a floor outside `[0, 100]` or a duplicate id is an `::error` in the lint and test jobs, never a fallback to the standard or a silent pass.
- **Lowering it.** When a figure is better than its baseline (a baselined test now passes, a rule's count fell, coverage reached a whole point above the floor), the gate passes, and writes to the job summary and as a `::notice` what improved and the replacement JSON. Run `ci-local.sh --write-debt-baseline` to write the same lower figures, and commit the file. The writer never raises a figure: it takes the minimum of the file and what it measures (pyright, pytest with `-rfE`, coverage), drops fixed ids and rules at 0, keeps `set` and `expires`, never adds a section, and refuses to write anything if a measurement is worse than the file. A person commits it; no bot does. The lint job's notice holds the pyright figures and the test job's the test ids and the coverage floor, each as a whole file; the writer does all three at once.

### Django

The gate has nothing Django-specific. The template needs three additions:

```toml
[tool.pytest.ini_options]
DJANGO_SETTINGS_MODULE = "<project>.settings"   # pytest-django reads it
addopts = "-ra --strict-markers -n auto --cov=<package>"

[dependency-groups]
dev = [
    # …the template's six, plus your own pins of:
    "pytest-django==<version>",
    "django-types==<version>",   # stubs written for pyright
]
```

- **The database.** Start Postgres in the test job and hand its address to your settings through the job environment:

  ```yaml
      with:
        postgres-image: postgres:17
        job-env: |
          DATABASE_URL=$CI_POSTGRES_DSN
  ```

  Your settings read `DATABASE_URL`, for example with `dj-database-url`. The user is `postgres`, so pytest-django can create one test database per xdist worker.
- **Pyright.** `django-stubs` relies on a mypy plugin for what Django adds at runtime (`objects`, `id`, reverse relations), and pyright runs no plugins. On a Django tree without stubs it reports those attributes as errors; agile42-TCC had 554, 428 of them in tests. Use `django-types`, and declare whatever is still missing on the model, such as `id: int` or `objects: ClassVar[models.Manager[Self]]`. `mypy-strict` with the plugin is accepted only where `pins.toml` allows it.

airia-ci ships no separate Django template: these are the only differences.

### Secrets in test fixtures

gitleaks scans the whole tree, fixtures included. A key that exists only for a test is better generated at test time. One that must be committed is allowed in one of two ways:

- `.gitleaksignore` at the root: one fingerprint per line, in the form `path:rule:line` (e.g. `tests/fixtures/cfg.py:aws-access-token:1`). The gate's log only counts the leaks; `gitleaks dir --redact -v .` at the pin prints each one's `Fingerprint:`. An entry stops matching when its line moves, so keep the fixture stable.
- `# gitleaks:allow` at the end of the line, for a single string in source code.

Either one is reviewed like code: say in the PR that the value is not a real secret.

## About this guide

Tasks for a repository that calls airia-ci. What each piece is lives in the [README](README.md); the call contracts are the headers of [`reusable-claude-review.yml`](.github/workflows/reusable-claude-review.yml) and [`reusable-claude-respond.yml`](.github/workflows/reusable-claude-respond.yml), and they win over this page.

## Wire a repository

From the root of its checkout, logged in with `gh`:

```
python3 <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/scripts/init.py -H 'Accept: application/vnd.github.raw')
```

It writes only the files that are missing:

- `.github/workflows/claude.yml`, the `@claude` caller;
- in a Python repository with no pull-request workflow, `.github/workflows/ci.yml`, the [standard](#adopt-the-standard) gate, which runs the review itself; and the missing blocks of [`templates/python/pyproject.toml`](templates/python/pyproject.toml) in its `pyproject.toml`;
- otherwise the `claude-review` job at the end of your pull-request workflow; with no such workflow, `.github/workflows/merge-gate.yml`, whose placeholder gate fails until you put your real gates in it; with several, it prints the job for you to add to the one that gates merges;
- `.github/claude-review.md`, your review rules, to fill in.

Then it sets the `CLAUDE_CODE_OAUTH_TOKEN` secret (from that environment variable, or by running `claude setup-token`) and offers a ruleset on the default branch: changes only by pull request, with the gate jobs required and every commit signed and verified, no force-push or deletion. A private repository needs GitHub Pro (personal) or Team (organization) for it. `--runner '["ubuntu-24.04"]'` uses GitHub's runners instead of the Thor pool (see [Run on GitHub's runners](#run-on-githubs-runners) for who must); `--yes` answers every question yes.

**Which credential (airia-ci#142).** The review tries the credentials its caller passes, in this order, and skips an empty one: the Console API keys `ANTHROPIC_API_KEY_1`, `ANTHROPIC_API_KEY_2` and `ANTHROPIC_API_KEY_3`, then the Claude subscription tokens `CLAUDE_CODE_OAUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN_FALLBACK`. The caller decides which of its secrets fills which place, so the order of the keys is the caller's and changes in the caller's file:

```yaml
    secrets:
      ANTHROPIC_API_KEY_1: ${{ secrets.THE_KEY_TO_SPEND_FIRST }}
      ANTHROPIC_API_KEY_2: ${{ secrets.THE_NEXT_KEY }}
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

The next one is tried when the credential was refused: its credit is used up, it reached a usage or spend limit, or its login was refused (401, 403). After an API key it is also tried when the run ended before any model answer, for example because Claude Code could not start; the log shows the error. A review that failed for another reason after the model had answered is not run again, so it is never paid twice. If an account behind a key buys credit or reloads it automatically, its key is never refused for lack of credit and the reviews go on spending there: set a spend limit in the Console. `ANTHROPIC_API_KEY` without a number is accepted and unused, so a caller that already passes it pays nothing with it. `@claude` runs on `CLAUDE_CODE_OAUTH_TOKEN` alone.

A key's run calls `claude -p` directly, because API credit can exclude runs of claude-code-action; the tokens' runs stay on that action. The direct run (`claude_direct.py` in the `claude-limit` action) has the same prompt, model family (`sonnet`, which is what the tokens' runs use), settings and posting. It uses a key only when a person with write access started the run and the checkout has the PR's base branch, whose Claude configuration (`.claude`, `.mcp.json`, `CLAUDE.md` and the like) replaces the PR's own for the run. Otherwise the log says *API key not used* and why, and the next credential is tried.

**What a review cost.** Every run writes one line to the log of the `claude-review` job, in this fixed form:

```text
claude-cost: month=2026-12 credential=ANTHROPIC_API_KEY_1 outcome=answered usd=0.601234 repo=owner/name run=1234567890
```

`credential` is the place in the caller's list, never a value. `outcome` is `answered` (this credential wrote the review), `refused` (the next one was tried), `no-answer` (the run ended before any model answer; after an API key the next one was tried) or `failed` (it ended without a review after the model had answered). `usd` is the run's `total_cost_usd`, or `unknown` when the run ended without one; for an OAuth token it is Claude Code's estimate and the subscription covers it. To add up: sum `usd` per `month` and `credential` over the lines of all runs.

The script is fetched from `main` and writes `@main`. It commits nothing: commit the files on a branch and open a PR. That PR's own gate run is the first review.

## Adopt the standard

From `ci-v5` on, a Python repository's merge gate is the AIRIA quality standard, `reusable-python-gate.yml`. Every repository runs the same gates, with the tool versions in [`pins.toml`](pins.toml), and the same configuration on a laptop, on another machine and in the cloud. A project may **add** to it. It may **not weaken** it, and code enforces that, not this page.

1. **One workflow file**, `.github/workflows/ci.yml` (`init.py` writes it for a Python repository that has no pull-request workflow):

   ```yaml
   name: CI

   on:
     pull_request:
       types: [opened, synchronize, reopened, ready_for_review]
     push:
       branches: [main]

   permissions: {}

   jobs:
     ci:
       permissions:
         contents: read
         pull-requests: write
         issues: write
         actions: read
         checks: read
       uses: AIRIA-Systems-GmbH/airia-ci/.github/workflows/reusable-python-gate.yml@main
       secrets:
         CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
         CLAUDE_CODE_OAUTH_TOKEN_FALLBACK: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN_FALLBACK }}
   ```

   It replaces the repository's own lint, type and test jobs and its `claude-review` job, because the gate runs the review itself. Keep `claude.yml` for `@claude`.
2. **Protect the branch**: from the checkout, with your `gh` login, run
   `python3 <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/scripts/init.py -H 'Accept: application/vnd.github.raw') protect`.
   It writes the "Restrict Direct Merge on Main" ruleset, or rewrites the existing one into the standard form:
   - no bypass;
   - changes by pull request only, up to date with the base;
   - review threads resolved;
   - signed commits;
   - no force-push or deletion;
   - required checks `ci / gate` and `ci / claude-review / claude-review`.

   The `ci` prefix is the name of your calling job, read from your workflow.

What the gate expects of the repository. It fails, and says what is missing, when any of these is not true:

- `.python-version` is committed. Its Python must be one of `pins.toml`'s `[python] allowed`.
- `uv.lock` is committed, and `uv sync --locked` works.
- Every `airia-*` package in `uv.lock` that comes from a registry comes from `https://pypi.de.airia.systems/simple/`. Declare the index (`[[tool.uv.index]]` with `name = "airia"`, that `url`, `explicit = true`) and name each package under `[tool.uv.sources]` (`airia-x = { index = "airia" }`); a transitive one must be declared as a direct dependency for this. Path, git, editable and workspace sources are fine.
- pytest, pytest-cov and coverage are in a dev group, at or above their pins (`uv add --dev pytest==<pin> pytest-cov==<pin> coverage==<pin>`). The same goes for mypy under `mypy-strict`, and for import-linter when `[tool.importlinter]` exists. They run inside your environment, at your locked versions.
- pytest measures your package: `addopts = "--cov=<package>"` under `[tool.pytest.ini_options]`. With no coverage report, or with `--no-cov`, the test job fails, because there is no figure to hold to the floor.
- The tree is `ruff format`ted, every file carries REUSE licence information, and every action in `.github/` is pinned to a commit (zizmor, with the standard policy; only `AIRIA-Systems-GmbH/airia-ci/*` follows a branch, `@main`).
- No workflow step runs a tool unpinned: `uvx ruff`, `uv run --with ty`, `uv tool run x` and `pipx run x` are refused. Pin it (`uvx ruff@0.17.0`, `--with ty==0.0.20`), or lock it and call it with `uv run`.

### What runs

| Check | What it runs | Required |
|---|---|---|
| `ci / lint` | ruff check, ruff format --check, the [ruff floor and the `# noqa` baseline](#ruff-the-floor-and-the-suppression-baseline), the type checker, import-linter (when configured) | |
| `ci / changes` | whether the PR touched anything but docs (`.md` files, experiment event logs, `docs-paths`) | |
| `ci / test …` | pytest per Python, at the coverage floor, listing the slowest tests (`--durations`) | |
| `ci / security` | reuse lint, pip-audit over the locked requirements, gitleaks over the tree, zizmor over `.github/` | |
| **`ci / gate`** | red unless every job above, and every extra job, succeeded; a skipped job is not a pass, except `lint` and `test` on a docs-only PR | required |
| **`ci / claude-review / claude-review`** | the automatic review, after `gate`, even a red one; with no Claude credential it fails, and says why | required |

The same gates on a laptop, at the versions in `pins.toml`; `ci-local.sh` ([Quick start](#quick-start-adopt-the-standard-in-a-python-repository), step 3) runs the first four for you:

```
uv sync --locked
uv run ruff check . && uv run ruff format --check .        # or uvx ruff@<pin> if ruff is not locked
uvx --from 'pyright[nodejs]==<pin>' pyright --pythonpath .venv/bin/python .
uv run pytest --cov-report=term-missing --cov-fail-under=90
uvx reuse@<pin> lint
uv export --locked --no-emit-workspace --format requirements-txt -o /tmp/req.txt && uvx pip-audit@<pin> --disable-pip -r /tmp/req.txt
gitleaks dir --redact .
uvx zizmor@<pin> --offline .github
```

### Extend it

| Input | What it adds | Limit |
|---|---|---|
| `coverage-floor` | a higher floor | refused under 90 |
| `debt-ratchet` | `true` holds failing tests, pyright errors and the coverage floor to a dated, shrinking `.airia/debt-baseline.json` | [Debt baseline](#debt-baseline-a-dated-exception-that-only-shrinks); expires within 90 days |
| `type-checker` | `mypy-strict` instead of `pyright` | only where pins.toml allows it (AIRIA-process); `ty` is refused until its 1.0 |
| `python-versions` | more Pythons, e.g. `'["3.12", "3.13"]'` | each from `pins.toml`'s allowed list |
| `paths` | what ruff and the type checker read | |
| `postgres-image`, `qdrant-image`, `job-env` | service containers for the tests; `CI_POSTGRES_DSN` / `CI_QDRANT_URL` mapped onto your names | |
| `extra-jobs` | your own gate jobs, counted by `ci / gate` | see below |
| `runner` | GitHub's runners (`'["ubuntu-24.04"]'`) for a public repository or one outside AIRIA-Systems-GmbH | |
| `durations` | how many of the slowest tests pytest lists after every run (default 25; `0` lists all) | always printed; there is no way to switch it off |
| `pytest-workers` | pytest-xdist workers for the test job (`-n N`); a positive number or `auto`; default empty, which keeps your own addopts (the intended shared default is 4, later) | needs `pytest-xdist` in your dev dependencies, or the job fails with `No xdist`. (airia-ci#154) |
| `test-budget-minutes` | the minutes the test job's pytest step may take (default `10`; the wait for a runner slot is not counted); over it the job prints `::warning title=Test budget::` and a summary line; empty turns the report off | warning only, it never fails the job; anything but empty or a positive whole number is refused before pytest runs. (airia-ci#156) |
| `shards` | how many parallel jobs the test job is split into: a whole number from 1 to 8, default `1` (today's single `test` job, unchanged). With N > 1 the test job is a matrix: each `test <python> shard i/N` job runs a share of the test files (whole files, balanced by test count from `pytest --collect-only -q`) at `-n 4` (never more; `pytest-workers` may only lower it), a `coverage` job combines the shards' coverage data and holds the floor, and `ci / gate` still reports one result, so your required checks do not change. Nothing is pinned: you call `@main`, and nothing is added to your lockfile | needs `pytest-xdist`; `-q` must not be in your `addopts` (refused, not guessed); ignored when `shard-groups` is set; an empty slice passes; on runners with different workspace paths, see [Shards](#shards). (airia-ci#168) **Shards only help with as many free runners as shards**: on a lane with a single runner the shards run one after the other and cost more wall time (Portfolio-Dashboard#267 on one runner: about 27 min sharded against 14.6 min unsharded), so count your runners before setting it. Each shard runs whole files by node, so a test that does `from conftest import X` (which resolves to whichever `conftest.py` pytest imports first) can break: put shared helpers in a named module (Portfolio-Dashboard moved them to `tests/architecture_support.py`). |
| `shard-groups` | named shards instead of the by-file split, one `name: paths` per line: [Shards](#shards) | files and directories only; at most 7 groups; `shards` is then ignored. (airia-ci#181) |
| `shard-workers` | `name: N` lines, a named shard's `-n` (a group, or `rest`); a shard not named gets `pytest-workers`, else 4 | 1 to 4, never more; only with `shard-groups` |
| `uv-sync-args` | extra arguments for the gate's `uv sync --locked` in every job that syncs (lint, test, each shard, coverage), for a project whose pytest, pytest-cov or test dependencies live in an extra or a dependency group: `--extra dev`, `--group test` | only these: `--extra`, `--no-extra`, `--group`, `--only-group`, `--no-group`, `--no-install-package`, each as `--name value` or `--name=value` (letters, digits, `.`, `_` and `-`), and `--all-extras`, `--all-groups`, `--no-dev`, `--no-default-groups`, `--no-install-project`, `--no-install-workspace`. Anything else fails the job, such as `--project`, `--directory`, `--no-config`, `--python` or `--managed-python` (for the interpreter use `.python-version` or `python-versions`). `security` syncs nothing and its pip-audit export does not take these arguments, so it audits what it did before. `ci-local.sh` does not take them either. (airia-ci#184) |
| `rust-sdist-build` | `true` when a dependency is shipped as an sdist with Rust and compiles in CI: before the sync, `CARGO_TARGET_DIR=/var/cache/ci/cargo-target/<repo>` (without that volume, or when it is not writable, `.cargo-target` in the workspace, hidden through `.git/info/exclude`), `CARGO_PROFILE_RELEASE_LTO=false` and `CARGO_PROFILE_RELEASE_OPT_LEVEL=1`, for the rest of the job; uv keeps the built wheel in its cache, so it compiles once | default `false`; it installs no Rust toolchain. (airia-ci#184) |
| `docs-paths` | the docs-only fast path, see below | some paths are never docs |
| `records-paths`, `records-tests` | the records fast path, see below: record or doc paths your own tests read, and the pytest arguments of the tests that read them | a records run holds no coverage floor; the push to the default branch runs everything; `.github`, tests, code and tool configuration are never records |
| `extra-allow`, `extra-deny`, `extra-prompt` | the review's allowlist, denylist and prompt | the shared deny list always wins |

There is no `skip-*` input, and none will be added.

**Before you set `rust-sdist-build`.** All of the repository's jobs and PR branches build in one directory on the cache volume, so that one compile serves them (without the volume, each job builds in its own workspace).

- **The first build after a version bump is serial.** Cargo locks its target directory, so jobs on one volume that compile at the same time (lint, each Python, each shard) wait for one another. In `lint` the wait counts against the toolchain step's 20 minutes.
- **Trusted branches only.** What one branch's build leaves in the directory, a later build of another branch, the default branch included, can reuse. Set `rust-sdist-build` only in a repository whose gate runs trusted branches only.

### Shards

**Named shards** (`shard-groups`) put the split in your hands, for suites that need their own worker count or whose files do not balance:

```yaml
    with:
      shard-groups: |
        unit-engine: tests/unit/engine
        unit-api: tests/unit/api tests/unit/cli
        acceptance: tests/acceptance
      shard-workers: |
        unit-engine: 3
```

That is four jobs: the three groups and `rest`, the whole suite with an `--ignore` for each of their paths, so a directory you add tomorrow runs in `rest` without touching the workflow. `rest` passes when nothing is left for it; a group that collects no test fails. A group takes **files and directories only**. An option (`-m`, `-k`, `--ignore`) or a `::` id is refused, because `rest` ignores the whole path and whatever the group left out would run nowhere; so is a path that does not exist, or one that overlaps another group's. The jobs are numbered (`shard 1/4`, in the order of your lines, `rest` last) and each log names its group. Your required checks do not change.

**With `debt-ratchet`**, a shard judges nothing: it records its failing ids and pytest's exit code, and the `coverage` job holds the union to `.airia/debt-baseline.json` once. It fails when a shard left no result. If it fails on a flaky test, re-run **all** jobs: re-running only the failed ones judges the same recorded results again.

**Memory.** Each shard job adds the peak resident memory of its pytest process tree to the step summary, sampled every second: a short spike can be missed, and memory two processes share counts twice. It never fails the job.

**Different workspace paths.** Coverage data holds absolute paths. If your runners check out to different directories, map them onto your tree in `pyproject.toml` (the `coverage` job reads it; `relative_files` is then not needed): `[tool.coverage.paths]` with `source = ["src/", "*/src/"]`, the first entry your own directory.

**The docs-only fast path.** A PR that changes only documentation need not wait for the test matrix. A PR that mixes documentation with any other file takes the full path (unless `records-paths`, below, names every other file), and a push to the default branch always runs in full (airia-ci#204). Every `.md` file (any case), wherever it lives (`.airia/`, `.github/` and `tests/` included), and every experiment event log (a `.jsonl` file directly under an `events/` folder of an `.experiment/` folder) is documentation, with no input set (airia-ci#124). Name any other documentation in `docs-paths` as git glob pathspecs, one per line:

```yaml
    with:
      docs-paths: |
        docs/**
```

When every path a pull request changes is documentation (for a rename, both the old and the new path), `ci / lint` and `ci / test` are skipped and `ci / gate` passes on the rest: `security`, which still checks the docs for REUSE information and secrets, and every extra job. In glob pathspecs `*` stops at `/`, so `docs/*` is one level and `docs/**` is everything under `docs/`. Everything still runs on a push to the default branch, on any event but a pull request, and on a PR that changes no file. Apart from `.md` files and event logs, some paths are never docs, whatever the patterns say: `.airia/` (suites read it), `.github/`, every `tests/` or `test/` directory, Python sources, and the files that configure the tools or the build (any `*.toml`, `uv.lock`, `.python-version`, `setup.cfg`, `*.ini`, `.importlinter`, `.coveragerc`, `requirements*.txt`, `Dockerfile*`). Name your documentation narrowly all the same: anything else a pattern matches, such as a fixture outside `tests/`, skips the tests. The required checks stay `ci / gate` and the review, so the ruleset does not change.

**The records fast path** (`records-paths` and `records-tests`, off by default; airia-ci#175). `docs-paths` skips what your tests do not read. For the record or doc paths they DO read (your `stories/`, `.airia/memory/` kinds), name them in `records-paths` and the pytest arguments of the tests that read them in `records-tests` (a marker, `-m records`, or test paths). A pull request whose every changed path is documentation (always docs, or in `docs-paths`) or in `records-paths`, with at least one in `records-paths`, runs `ci / test` on `records-tests` only, at no coverage floor, and skips `ci / lint` and the coverage job; `ci / gate` passes on that subset, and `security` and your extra jobs still run. Both inputs govern only files that are not documentation already: a PR of `.md` files and event logs alone runs no records tests, whatever `records-paths` lists. For every other `.airia/` path this is the only way it is lifted out of the never-docs rail, and only the ones you list. It is off without `records-tests`, and with `debt-ratchet`. Build `records-tests` from your own grep of what reads those paths: a test that reads a record and is not listed is not run before the merge (the push to the default branch runs everything, so a miss shows on main).

An extra job of your own goes before the gate, and its result is handed in:

```yaml
jobs:
  e2e:
    runs-on: ubuntu-24.04
    steps: [...]
  ci:
    needs: [e2e]
    if: always()          # without it a red e2e skips the whole gate, and `ci / gate` never reports
    permissions: { contents: read, pull-requests: write, issues: write, actions: read, checks: read, statuses: write }
    uses: AIRIA-Systems-GmbH/airia-ci/.github/workflows/reusable-python-gate.yml@main
    with:
      extra-jobs: ${{ toJSON(needs) }}
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      CLAUDE_CODE_OAUTH_TOKEN_FALLBACK: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN_FALLBACK }}
```

### May add, may not weaken

- **May:** raise the floor; name more documentation for the docs-only fast path (`docs-paths`); test on more allowed Pythons; add your own jobs through `extra-jobs`; add review rules (`.github/claude-review.md`, `extra-allow`, `extra-deny`); lock a newer version of a tool than the pin; enable more ruff rules than the floor; switch floor rules off per file for test paths _(proposed)_ and for `migrations/`, which ruff skips; lower `.airia/ruff-baseline.json` and `.airia/debt-baseline.json`; fail on the ruff floor before the 2026-10-22 cut-over (`[tool.airia] ruff-floor = "error"`).
- **May not:** lower the coverage floor, in the input or in `pyproject.toml`, except through a valid [debt baseline](#debt-baseline-a-dated-exception-that-only-shrinks) (`debt-ratchet: true`): its `coverage.floor` may be under 90 until its `expires`, at most 90 days after `set` (the Architect's design, `design/gate-debt-ratchet.md`, amendments A to C), and may only rise; switch a gate off; use a type checker outside the list; lock a tool below its pin; run a tool unpinned; add a bypass to the ruleset or drop a required check; enable fewer ruff rules than the floor (a narrower `select`, no `select`, or a global `ignore` of a floor rule); switch a floor rule off per file outside tests and `migrations/`; suppress a rule with `# noqa` more often than `.airia/ruff-baseline.json` records. Until 2026-10-22 (UTC) the last three only warn; from that day on they fail the lint job, so onboard first: `ruff check --fix`, `ruff format`, `ruff check --add-noqa`, then record the baseline, all in one `ci-local.sh --onboard`.

The weekly conformance scan (`conformance.yml`) checks each consumer against this list. It prints how many lines each consumer falls short by in its run summary (the lines themselves only in a local `--details` run, since the logs are public), and files no GitHub issue.

## Skip heavy jobs on a docs-only or records-only pull request

About half of merged pull requests change only documentation, and every job reruns for nothing. The `changes` action tells a lane whether a pull request touched anything outside the paths **the lane has audited as safe to skip**. It reads the changed files from the API (both sides of a rename), so the job needs no checkout.

```yaml
jobs:
  changes:
    runs-on: ubuntu-24.04
    permissions:
      pull-requests: read
      statuses: write # posts the fast-path marker (a commit status); without it every run is a full run
    outputs:
      code: ${{ steps.changes.outputs.code }}
    steps:
      - id: changes
        uses: AIRIA-Systems-GmbH/airia-ci/.github/actions/changes@main
        with:
          skip-paths: |
            docs/**

  test:
    needs: changes
    if: ${{ !cancelled() && (needs.changes.result != 'success' || needs.changes.outputs.code != 'false') }}
    # ... the lane's heavy job, unchanged
```

Two kinds of file are always docs, in every repository and with no input (airia-ci#124): every `.md` file (any case), wherever it lives (`.airia/`, `.github/` and `tests/` included), and every experiment event log, a `.jsonl` file directly under an `events/` folder of an `.experiment/` folder. They are decided ahead of `records-paths`. A pull request that mixes them with any other file takes the full path, unless every other file is named by one of your lists (`skip-paths`, `modified-skip-paths` or `records-paths`, below). A push to the default branch takes no fast path and runs in full.

`code` is `'false'` only for a `pull_request` whose every changed path is one of those or matches `skip-paths`. It is `'true'` for anything else: a push or `merge_group` event, an empty file list, 3000 files (the API's cap), a failed or cut read, one path that is neither. The step summary says how many paths matched.

- **The `if` must fail open too.** A bare `if: needs.changes.outputs.code != 'false'` gets GitHub's implicit `success()`: if `changes` itself fails, the heavy job is skipped and a skipped job satisfies the required check, so a broken classifier would merge untested code. Use the full condition above: it runs the job whenever `changes` did not succeed (airia-ci#176).
- **Gate only the heavy jobs** (test, lint, type-check) with the `if`. **Never** a security, REUSE or gitleaks job: they run on every pull request. A job-level `if` reports the required check as skipped, which satisfies it; do not use `on.paths` or `paths-ignore`, which leave a required check pending. A job that `needs` a gated job is skipped too: give it `if: ${{ !cancelled() && needs.test.result != 'failure' }}`, or the skip reaches it.
- **Records that tests read, and edits that matter only as edits** (airia-ci#175). Two more optional inputs and a second output, all additive. `modified-skip-paths`: pathspecs skippable only when the file's status is `modified`; an added, removed or renamed file there is code (a record kind a lane reads by name, not by content); `.md` files and event logs are docs whatever their status. `records-paths`: the record or doc paths the lane's tests DO read. The output `scope` is `none` (every path skippable: `code` is `false`, skip the heavy jobs), `records` (every path skippable or a records path, at least one records path: `code` stays `true`, the lane runs only its own records tests and skips the rest) or `all`. A lane that uses `records` puts its own condition on each job: lint and type-check on `needs.changes.outputs.scope == 'all'`, the test job always, with its records tests selected when `scope == 'records'`; the required check passes on the subset and a push to the default branch still runs everything. Each lane lists in `records-paths` only what its own grep shows, and picks `records-tests` (a pytest marker or a path list) itself: airia-ci does not know which tests read which record.
- **Patterns are git pathspecs**, as `docs-paths` of the Python gate reads them: `*` crosses `/` (so `*.md` is every Markdown file in the tree), `docs/**` is everything under `docs/`, and `:(glob)*.md` stops at one directory. A path with no match makes the whole change code.
- **airia-ci does not decide which paths are safe.** List a path only after you have checked that no test or script of your repository reads it.

| Lane | `skip-paths` |
| --- | --- |
| Docs only | `docs/**` (`.md` needs no line) |
| Records-aware (a repository whose records live under `.airia/`) | `docs/**`, plus **only** the non-`.md` record paths audited as unread by its tests (its `.md` records are docs already) |

A records-aware lane lists each non-`.md` record path it has audited, one by one; one it did not list (a config file, a JSON record) is code. Add one `skip-paths` line only with the audit in the pull request.

## Skip the rerun of an already-tested tree

A merge to the default branch usually produces a tree byte-identical to the pull request's head (most merges in AIRIA-process and AIRIA-framework), and the push run repeats the whole PR suite. The `tree-tested` action says when that repeat proves nothing: on a `push`, `tested` is `'true'` only when the pushed commit's tree equals the tree of the head of the PR that merged it **and** the same workflow passed on that head as a `pull_request` run that tested everything. No merged PR, another tree, no green run, a fast-path run, or any API error gives `'false'`; `pull_request`, `schedule`, `workflow_dispatch` and `merge_group` always give `'false'`, so they run in full. The reason (PR, head sha, run URL) is an output and on the step summary.

```yaml
jobs:
  tree:
    runs-on: ubuntu-24.04
    permissions: { contents: read, pull-requests: read, actions: read, statuses: read }
    outputs:
      tested: ${{ steps.tree.outputs.tested }}
    steps:
      - id: tree
        uses: AIRIA-Systems-GmbH/airia-ci/.github/actions/tree-tested@main
        with:
          workflow: merge-gates.yml   # this workflow's own file name

  test:
    needs: tree
    if: ${{ !cancelled() && needs.tree.outputs.tested != 'true' }}
    # ... the heavy job, unchanged
```

- **A docs-only or records-only run does not count** (airia-ci#204), so the push after such a merge runs everything. The `changes` action and the Python gate post the commit status `airia-ci/fast-path` on the PR head when they skip tests (it was an artifact until the org's artifact quota made that upload fail, so the fast path never took effect); `tree-tested` answers `'false'` for a head that has it. Legacy artifact markers `airia-ci-fast-path-*` are still read for now: a run that has one, a run created before 2026-12-20 (UTC) and a merge over 5 days after its run (those were kept 7 days) give `'false'`. A classifier of your own that skips tests on a pull request is not seen: post a commit status with the context `airia-ci/fast-path` on the PR head when it does.
- **The status is a call-contract change** (airia-ci#238): the job that runs `changes` and the caller's `ci` job of the Python gate need `statuses: write`, and a `tree-tested` job `statuses: read`. Every consumer now grants it. Callers granted (each PR merged on main, with its merge commit):
  - AIRIA-digital-factory#70 (2de7ce7)
  - AIRIA-admin#42 (8d89069)
  - AIRIA-PnP#300 (7f092dd)
  - AIRIA-process#1414 (ce23f65)
  - AIRIA-DevTools#1054 (fd4c7f5)
  - AIRIA-framework#1623 (e5d844e)
- **Gate only the heavy jobs.** Security, REUSE and gitleaks keep running. With the `changes` action too, combine both conditions in one `if`.
- **The required aggregate check must treat the skip as passing**, as it does a records-only skip: a gate job with `if: always()` that fails only on `failure` or `cancelled` results of its needs, never on `skipped`. A job that `needs` a skipped job is skipped too: give it `!cancelled() && needs.test.result != 'failure'`.
- **The name must be this workflow's file**: the PR run is looked up with `GET /actions/workflows/<workflow>/runs?head_sha=…&event=pull_request&status=success`. A different workflow's green run never counts.
- **What "already tested" means.** A `pull_request` run tests GitHub's merge ref (the head merged into the base as it was then), not the head commit alone. The rule compares the merged commit's tree with the head's tree and requires the green run of that head; it does not check that the base was unchanged since that run. When main moved after the last PR run and the final tree still equals the head tree, the tree shipped is the head's, which the run tested merged with an older base. Equal trees make this rare; a lane that wants the stricter reading requires its branch protection to demand an up-to-date branch. The weekly timing report reads the push runs of the `main` branch only.
- Token needs `contents: read`, `pull-requests: read`, `actions: read`, `statuses: read`. The weekly timing report counts the push runs that retested a green tree, so the saving shows up there.

## Write your review rules

`.github/claude-review.md` is read by the reviewer before anything else. Put there only what is particular to the repository: how each gate runs locally, what a reviewer must not run, and the traps a newcomer falls into. The review procedure itself lives in airia-ci; do not restate it.

## Give the reviewer your toolchain

If the reviewer should be able to run something CI does not cover, add a composite action at `.github/actions/claude-toolchain/action.yml` that installs it. Both workflows run it after the checkout when it exists. Have it write what it provisioned, and what it could not, to `$RUNNER_TEMP/claude-toolchain-status.md`; Claude reads that file first.

## Let Claude run your gates

Claude's Bash is an allowlist (read-only commands and the common Python gate runners), not a bare `Bash`. A command outside it is refused, and the reviewer reports that gate as not run. Add your own in `extra-allow`, one Claude Code rule per line, and put dangerous repository CLIs in `extra-deny`:

```yaml
    with:
      extra-allow: |
        Bash(cargo test:*)
        Bash(cargo clippy:*)
      extra-deny: |
        Bash(my-money-cli:*)
```

The review and `@claude` are separate callers: set the same lists on both. The shared deny list always wins.

## Pin your quality tools

On the standard ([Adopt the standard](#adopt-the-standard)) the gate installs the tools at the pins and refuses unpinned ones. Until then, your own gate jobs install their linters and type checkers, and airia-ci does not. Pin every one of them. `uv run --with ty ty check` or `uvx ruff check` installs whatever was released last night, so a new diagnostic turns your PR red on files it never touched (airia-ci#37: a `ty` release did that to SiteBuilder).

Put the tools in a dev dependency group with an exact version (`uv add --dev ty==<version> ruff==<version>`) and call them as `uv run ty check …` and `uv run ruff check …`, so `uv.lock` holds the version and a bump is its own PR that shows the new diagnostics. A one-off `--with ty==<version>` also works, but nothing tells you when it is stale. `uv run ty` is not in the reviewer's default allowlist: add `Bash(uv run ty:*)` to `extra-allow` so the review can run it.

## Run on GitHub's runners

The CI pool (`[self-hosted, linux, x64, pool]`, the default) serves only AIRIA-Systems-GmbH's private repositories. A public repository, and any repository outside the organization (every `tumma72/*` one, private or not), passes `runner: '["ubuntu-24.04"]'` (GitHub's runners; a private repository spends its owner's Actions minutes), unless it has a self-hosted runner of its own registered with those four labels, as `tumma72/CryptoStudio` does. Pass the same `runner:` (a JSON array of `runs-on` labels) to both callers.

## Use @claude

Mention `@claude` in a PR or issue comment, a review, or an issue body. Only someone with write or admin access can start it; anyone else is refused before anything from the repository runs. It can edit, commit and push to the PR's branch, never force-push.

Inputs of `reusable-claude-respond.yml` worth knowing:

- `gate-workflow: ci.yml`: on a PR, the results of that workflow's run for the head commit are given to Claude, as the review has them.
- `postgres-image` and `qdrant-image`: start a service container; their addresses are `CI_POSTGRES_DSN` and `CI_QDRANT_URL`. `job-env` maps them onto your own names, e.g. `AIRIA_DATA_POSTGRES_DSN=$CI_POSTGRES_DSN`.
- `extra-prompt`: repository-specific sentences for the system prompt, with no single quotes.

## Run the gate before you push

A PR that never ran the full suite locally costs a CI round per mistake. For a repository with its own workflows (the Python gate repositories have `ci-local.sh`, see the quick start), the pre-push hook makes the local run mechanical:

1. **Declare** the commands in `.airia-ci/local-gate.toml` and commit it:

   ```toml
   fast = "ruff check ."                          # seconds; runs on every push
   full = ["make lint", "make test-all"]          # what CI runs; one command or a list of steps
   ```

   For a Python gate repository, `full = "bash <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/python/ci-local.sh -H 'Accept: application/vnd.github.raw')"` is the whole declaration.
2. **Install** once per clone (every worktree of it shares the hook; re-run to update):

   ```
   bash <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/hooks/install.sh -H 'Accept: application/vnd.github.raw')
   ```

   It fetches `pre-push` and `ci-local-gate` from `main` into the clone's git directory and sets `core.hooksPath`. It refuses when `core.hooksPath` already points elsewhere, since that directory's hooks would stop running: call the installed `pre-push` from there instead.
3. **Run the full gate on the commit you push**, with a clean working tree: `python3 "$(git rev-parse --git-common-dir)/airia-ci-hooks/ci-local-gate"`. It runs each `full` step in order, times it, stops at the first failure, and on success writes a stamp at `$(git rev-parse --git-common-dir)/ci-local/<tree-sha>`. It refuses to run over uncommitted or untracked files: a pass over files the commit does not hold says nothing about the push.
4. **Push.** The hook runs `fast`, then refuses the push unless every pushed commit's tree has a stamp. The stamp is the tree's, so an amend or reword keeps it and any file change needs the gate again. A repository without `.airia-ci/local-gate.toml` is not gated.

`CI_LOCAL_SKIP=1 git push` skips both, for a human with a reason. **Agents never set it**: the red CI rounds it saves are exactly the ones this hook exists to prevent.

## Merge only through the guard

`python3 scripts/merge_guard.py --repo OWNER/NAME --pr N` from an airia-ci checkout exits 0 only when the PR is open, not a draft and mergeable; every check and status on the head is green (none pending) including a `claude-review` check (a check is judged by its most recent run on the head, as GitHub's merge box shows it: an earlier failed or cancelled run of the same commit does not count once a later one exists); the bot's latest review is of the head; that review lists no blocker or major finding (a reply does not answer one: the next review has to drop it); and every other finding it lists has a reply from a person, or an issue comment naming its id, posted **after** that review (a reply that predates a re-raise does not count, and a resolved thread is not a reply). Otherwise it prints every reason and exits 1 (2: a lookup failed). `--merge [--method squash]` first resolves the open bot-finding threads that are answered: those of the findings rule e accepted, and those the latest review no longer lists that a person replied in (the rulesets require resolved threads; an unanswered thread and any thread that is not a bot finding stays open), then merges, pinned to the head it checked, only after all of that holds. Agents merge through it, and read the review it checked first: the guard sees that a reply exists, not whether the reply is true.

The review job itself fails its check when the final review lists a blocker or major finding, so the required *Claude Review* check is red on that head until a later review drops it (airia-ci#191 announces the change).

## Get another review

The automatic review runs once per head commit. A push after it is reviewed again when its gates have finished green, so the required review check is never green on code no review saw (airia-ci#60). That re-review reads the earlier one and reports only what is new or still open, because a reviewer that re-rolls every push from scratch turns a PR into an endless back-and-forth. For a question in between, comment `@claude`.

**What a review looks like (airia-ci#73).** One *summary* comment, with the footer, says what was checked and holds the gate table and a link to each finding. Each finding is also its own PR comment: inline on its line, or a file-level comment when the line is not in the diff. Reply in that comment's thread, so that "every finding has a reply" can be read off the PR. A finding in a file the diff does not touch has no comment of its own (no thread could hold a reply): the summary carries its text, so answer it in a PR comment that quotes its id. Each finding comment carries a hidden marker naming the run, the finding id and its file; only the summary has the footer. On a re-review a finding still open from the earlier review is linked in the summary, not posted again, and a new one is posted. The review fails when Claude's final message has no `airia-findings` block or a finding in it breaks the schema. A block that is not JSON is repaired without a model where it can be (trailing commas, raw newlines, `.replace()` / `.strip()` after a string), and the summary says so (airia-ci#219). A block that stays unreadable is quoted in the summary: the check fails when its text names a blocker, major or critical severity, and otherwise passes with a *Findings block unreadable* warning. Such a review lists no findings, so the merge guard asks for no reply to them: read the quoted block.

There is no cap on reviews (Andrea, 2026-12-07): every new head gets one. The cap of three (airia-ci#62, #70, #145) was meant to make agents test locally before pushing; agents ran a couple of tests and pushed, and the review became almost the only line of defence instead of the last one. It is gone from airia-ci until the new process is rolled out and statistically shown to work. The `<!-- airia-review kind=... head=... -->` marker of a dispatched review no longer counts toward anything.

**The review runs only when every other gate is green** (Andrea, 2026-12-07: "the claude review should catch what's beyond all gates green"). Before any model call the job lists the calling run's other jobs; if one failed, was cancelled, timed out or is still running (a skipped one does not count), the review is held: no Claude run, an error annotation naming the gate, and the *Claude Review* check **fails**, so the head reads as unreviewed. The merge guard refuses it anyway (rule b: the review check is red; rule c: the bot has no review of the head). Fix the gate and push, or re-run it (`gh run rerun <run-id> --failed` also re-runs the held review once the gate is green). A caller that does not `needs` its gates sees the review held whenever it starts first.

Re-running the gate on the same commit (`gh run rerun --failed`) does not post a second review: once every other gate is green again (the hold comes first, so while one is red the review job stays failed and the table is left as it was), it rewrites the existing review's gate-results section with the new attempt's results.

## Run the framework bump plan (dry run)

**Dry run until [#94](https://github.com/AIRIA-Systems-GmbH/airia-ci/issues/94) question 2 is answered** (whether the AIRIA commit App gets pull-request and issue write). Until then the job reads and reports; it opens no PR, files no issue and pushes nothing.

The internal index resolves only inside the estate and airia-ci is public, so the plan runs on a private repository's runner: a scheduled `bump.yml` in AIRIA-framework calls the reusable workflow on its existing Thor runner (decided 2026-10-28; no new runner).

```yaml
name: bump
on:
  schedule:
    - cron: "7 */3 * * *"
  workflow_dispatch:
permissions: {}
jobs:
  bump:
    permissions:
      contents: read
    uses: AIRIA-Systems-GmbH/airia-ci/.github/workflows/reusable-bump-consumers.yml@main
    secrets:
      CONFORMANCE_TOKEN: ${{ secrets.CONFORMANCE_TOKEN }}
```

- **Inputs**, all optional: `runner` (JSON labels, default the Thor pool), `index-url` (default `https://pypi.de.airia.systems/simple/`), `recipients` (a path in the airia-ci checkout, default `bump-recipients.toml`).
- **Credential**: none is required. `CONFORMANCE_TOKEN` is optional and used only for reads (contents on the recipients). Without it the job reads with the caller's `github.token`, which sees only the caller's own repository and public ones, so every other private recipient is reported `not-reachable`. Whether `CONFORMANCE_TOKEN` is set on AIRIA-framework was not verified.
- **Result**: a plan per recipient in the job summary (package, locked, target, `bump`/`current`/`kept`/`not-moved`, and what holds it), and the outputs `moves`, `failed` and `plan` (JSON). The run **fails** when the index cannot be read, a recipient cannot be read, or a lock does not match its `pyproject.toml`; every recipient is tried and reported first, so a partial plan never reads as "nothing to bump".
- **Try it by hand**: `python3 scripts/bump_plan.py --dry-run --recipient <owner/name> --pyproject … --lock …` plans one recipient from local files.

## Release a pure-Python package

**Slice 1 of [#151](https://github.com/AIRIA-Systems-GmbH/airia-ci/issues/151).** One reusable workflow calls `airia-release publish` for a single standalone Python package. It does not build a native-code matrix or record provenance: that is slice 2, and it is not in this file. When `index-upload` is false the publish command passes `--index-pull`; that flag ships with DES-147's implementation, after airia-release 0.8.1, and until then the default pin fails closed at the argument parser. The call contract is the header of [`reusable-release-python.yml`](.github/workflows/reusable-release-python.yml); what follows is the part a caller has to get right.

The internal index resolves only inside the estate, so the job refuses a GitHub-hosted runner (`ubuntu-*`, `windows-*`, `macos-*`, or a runner that does not report `RUNNER_ENVIRONMENT=self-hosted`). The default `runner` is the Thor pool. A public repository cannot use this workflow.

```yaml
name: release
on:
  workflow_dispatch:
permissions: {}
jobs:
  release:
    permissions:
      contents: write
    uses: AIRIA-Systems-GmbH/airia-ci/.github/workflows/reusable-release-python.yml@main
    with:
      package: sample-package          # your distribution name
      # dry-run: false                 # the default is true, so a dispatch rehearses
    secrets:
      AIRIA_PYPI_PASSWORD: ${{ secrets.AIRIA_PYPI_PASSWORD }}
```

- **Permissions the caller must grant:** `contents: write` on the calling job, and nothing else. Do not grant `id-token: write` or `attestations: write`. There is no `attest-build-provenance` step. The workflow's own job asks for `contents: write` only.
- **Token rule (ADR-108):** the publish step sets `GH_TOKEN` to `github.token` and the workflow has no input or secret that can replace it. With that token the publisher is `github-actions[bot]`. A PAT or an app token would make the release provenance-unattested, and the fail-closed outcome is intended. Do not pass one.
- **Inputs**, `package` required, the rest optional:
  - `package`: the distribution name. It is passed as `--package` and, unchanged, as `--governed`.
  - `manifest`: path of `pyproject.toml` inside the repository, default `pyproject.toml`. The checkout is `subject/` with `fetch-depth: 0` (tags are `<package>/v<version>`), and the flag is `--manifest subject/<path>`. The project installed into the release venv is that file's directory: `./subject` for the default, and `subject/<dirname>` when the path is nested (`packages/foo/pyproject.toml` installs `subject/packages/foo`). With no `src/`, the CLI's no-version-symbol check walks the whole checkout.
  - `airia-release-version`: exact pin, default `0.8.1` (the `[release]` pin in [`pins.toml`](pins.toml)). Not a live lookup.
  - `dry-run`: default `true`. `--yes` is passed only when the caller's event is `workflow_dispatch` and this is `false`. A push, a pull request, or a dispatch that leaves the default passes `--dry-run`.
  - `index-upload`: default `true`. When `true`, the command gets `--index-url https://pypi.de.airia.systems/simple/` and the step's environment gets the password below. When `false`, the command gets `--index-pull` of that same URL and the password is not in the step environment. `--index-pull` ships with DES-147's implementation, after airia-release 0.8.1. Until then, `index-upload=false` with the default pin fails at airia-release's argument parser, and that fail-closed outcome is intended. The REQ-187 cutover sets this to `false`.
  - `runner`: JSON array of `runs-on` labels, default `["self-hosted","linux","x64","pool"]`.
- **Secret:** `AIRIA_PYPI_PASSWORD`, declared on the workflow and optional so the cutover can omit it. Pass it while `index-upload` is `true`. It is never a command argument, and when `index-upload` is `false` it is not in the step environment. The install of `airia-release` itself is an anonymous read of the same index.
- **What the job runs:** `uv venv .release`, then `airia-release==<pin>` into that venv, then `uv pip install --python .release --no-deps` of the manifest's directory (`./subject` for the default `pyproject.toml`, `subject/<dirname>` when it is nested) so `versioning-policy` can read that project's `importlib.metadata`. `--ref` is `github.sha`. `--default-branch` is the repository's default branch.

## Stay current

- **Call `@main`, never a pinned tag** (Andrea, 2026-10-20). Every fix that merges here reaches your next run; there is nothing to do. A build that turns red because of airia-ci is fixed here, in airia-ci: file it ([CONTRIBUTING.md](CONTRIBUTING.md)) and never pin back to a tag.
- **The `ci-vN` tags are history** and no longer move. A caller on one is frozen: no fix reaches it. Move it to `@main` (next section).
- **Which harness ran** is in every job's `ci-results/harness.md`: the airia-ci workflow, ref and commit (the review's copy also has the inputs you passed).
- **A change to the call contract** (an input, a secret, an output or the review footer) is announced in an issue on this repository before it merges, because no tag shields a caller from it. That is a promise of the maintainers, not something a check enforces.

## Upgrade to a new major

Every `ci-vN` is frozen, so leaving one means moving to `@main`:

1. In `.github/workflows/claude.yml` and in your gate workflow, change every `AIRIA-Systems-GmbH/airia-ci/…@ci-vN` to `@main`, and make the change the table below names for your tag and each newer one.
2. Open a PR. Check that the review's `harness.md` names `refs/heads/main`.

| Major | What a caller must change |
|---|---|
| `ci-v5` | Frozen at `62b3606` (`ci-v5.4`); move to `@main`. From `ci-v4`: no input, secret or output a ci-v4 caller passes changed. A Python repository then [adopts the standard](#adopt-the-standard): its gate jobs and its `claude-review` job give way to the one-file caller of `reusable-python-gate.yml`, and `init.py protect` makes `ci / gate` and the Claude review the required checks. Any other repository stops after the pin change. |
| `ci-v4` | Frozen; move off it. Add `checks: read` to the `permissions:` of both calling jobs (`claude-review` in your gate workflow, `claude` in `claude.yml`): without it the run fails at startup. With it, a gate that hit its `timeout-minutes` is reported as `cancelled (time cap)`, not as infrastructure. |
| `ci-v3` | Frozen; move off it. Drop the `FRAMEWORK_READ_TOKEN` secret from both callers: passing it fails with an undefined-secret error. Gate results are staged in `ci-results/` inside the checkout. |
| `ci-v2` | Frozen at `9ed10a6`; move off it. Its reviewer never sees the gate results (its prompt names `$RUNNER_TEMP` in a command Bash refuses). It replaced the bare `Bash` permission with the allowlist: gates outside it go in `extra-allow`. |
| `ci-v1` | Frozen; move off it. It still grants a bare `Bash`. |

## When something goes wrong

- **No review on the PR.** `claude-review` is red with *No review posted*: the run ended without review text. Treat the PR as unreviewed and comment `@claude please review`. *Review posted with a malformed findings block* means the summary is there but the `airia-findings` block is missing, breaks the schema, or is unreadable and names a blocking severity: read the summary.
- **Claude usage limit.** `claude-review` is red with *Claude usage limit*: the run's `rate_limit_event` was `rejected` and the run paid for no model turn (at most one turn, no cost), or its result names a usage or rate limit (also when the run ended as a "success" whose final message is the limit notice: it is never posted as a review). The error gives the reset time when the payload does (`resetsAt` as UTC, else the time the text names) and says the token authenticated: this is not a secrets problem. Between the OAuth tokens, a caller opts in to one retry by passing `CLAUDE_CODE_OAUTH_TOKEN_FALLBACK` next to `CLAUDE_CODE_OAUTH_TOKEN` (the job `init.py` writes passes it; a caller that omits it behaves exactly as before). When the primary run hits a usage limit, or its login is refused, and that secret is set, the review runs once more on the fallback token with the same prompt, and the posted review is the run that answered. When both accounts are at their limit, the job fails with one `::error title=Claude usage limit::` that says both accounts are at their limit and names both reset times (each as the run gives it, or `no reset time`), and nothing is posted. Andrea's `switch-ci-token.sh` sets both secrets. The title `::error title=Claude usage limit::` is fixed, the machine-readable signal for a coordinator; under RUL-portfolio-014 a failure caused only by the limit does not block a merge. *Likely Claude usage limit or auth failure* is the run that errored after at most one turn with no model usage, no cost and no limit signal: if that one persists past a reset, check the `CLAUDE_CODE_OAUTH_TOKEN` secret. Either way nothing is wrong with the PR: wait for the reset, then re-run the job or comment `@claude please review`.
- **The review job shows SKIPPED.** Its `if:` lacks `always()`: with a bare `needs:`, one red gate skips the review. The job `init.py` writes has it.
- **A draft PR was never reviewed.** The gate workflow's `pull_request` types must include `ready_for_review`.
- **No Claude credential.** The review was passed none of its credentials (see *Which credential* under [Wire a repository](#wire-a-repository)), or `@claude` was not passed `CLAUDE_CODE_OAUTH_TOKEN`: the repository has no such secret, or the caller does not pass it. `gh secret set CLAUDE_CODE_OAUTH_TOKEN -R <owner>/<repo>` is the usual fix. An `@claude` retry cannot help until then. `ANTHROPIC_API_KEY` without a number does not count: it is accepted and unused.
- **No Claude credential answered.** The review was passed API keys only, and each was refused, could not be used or got no answer from the model; the log says why for each. Nothing was posted, so the PR is unreviewed. Pass `CLAUDE_CODE_OAUTH_TOKEN` as well.
- **The review says a gate was not run, or lists permission denials.** The command is outside the allowlist: add it to `extra-allow` on both callers.
- **`@claude` does nothing.** The author lacks write access, or `claude.yml` is not on the default branch (comment events run the default branch's workflow).
