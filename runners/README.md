<!--
SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
SPDX-License-Identifier: Apache-2.0
-->

# runners/: the Thor runner pool as code

The scripts that provision and change the self-hosted runner pool (a Proxmox LXC container, "CT 144" in the Issues), and three read-only cost reports. The rules the pool runs under are in [POLICY.md](POLICY.md). Issue: [#29](https://github.com/AIRIA-Systems-GmbH/airia-ci/issues/29).

These are **operator scripts**. They run on the operator's Mac or inside the container, never in a consumer's workflow, so they are outside the consumer-shipped coverage gate (`tests/coverage_total.py` counts only `runners/measure.sh` of this directory, a script whose output decides pool changes). They are still linted: `ruff check .` and `shellcheck -x -S warning` in `self-test.yml`'s `lint` job.

The repository is public. No hostname, IP address, e-mail address, SSH target or token belongs in a file here: host values live in the operator's env file, below.

## Scripts

| Script | Runs where | What it does |
| --- | --- | --- |
| `provision.sh` | inside the container, as root | Idempotent base setup: apt packages, Docker (overlay2, log rotation), `gh`, a headless JRE, the `runner` user, shared caches under `/var/cache/ci`, Rust, `sccache`, `uv`, `/etc/profile.d/ci-cache.sh`, clang/cmake, the `en_US.UTF-8` locale, `/opt/hostedtoolcache`. |
| `register.sh <owner/repo> [count]` | operator's Mac | Pushes `add-runner.sh` into the container and registers `count` runners (default 2) for the repository, named `thor-1` … `thor-<count>`. Lists the repository's runners at the end. |
| `add-runner.sh <owner/repo> <index> [labels]` | inside the container, as root (called by `register.sh`) | Installs one persistent (not `--ephemeral`) actions-runner into `/home/runner/r-<slug>-<index>` and starts its service. Skips if the directory exists. Default labels: `pool,thor,linux,x64`. |
| `set-toolcache.sh [runner-dir…]` | inside the container, as root (called by `add-runner.sh`; run by hand for runners already registered) | Gives each runner its own tool cache, `/opt/hostedtoolcache/<runner dir name>`, and sets `AGENT_TOOLSDIRECTORY` to it in the runner's `.env`. Without arguments, every directory under `/home/runner` with a `.runner` file. Restarts nothing; prints "restart needed" for each runner whose `.env` changed. |
| `set-portlane.sh <runner-dir> <index>` | inside the container, as root (`add-runner.sh` calls it when given a lane; run by hand for runners already registered) | Gives the runner its own port lane, `10000+1000·index … 10999+1000·index` (index 0 to 11), and sets `CI_PORT_LANE_START` and `CI_PORT_LANE_END` in its `.env`. The index is explicit; the script refuses 12 or more and a lane another runner already holds. Restarts nothing; prints "restart needed" when the `.env` changed. `register.sh <owner/repo> <count> [first-lane]` passes lanes on. |
| `measure.sh [seconds [outfile]]` | inside the container, as any user (read-only) | Samples the container once a second for `seconds` (default 60) to read a burst ([#27](https://github.com/AIRIA-Systems-GmbH/airia-ci/issues/27)). One line per sample, to stdout or appended to `outfile`: UTC time, `load=` (1/5/15 min), `psi_cpu=`/`psi_io=`/`psi_mem=` (`some avg10` of `/proc/pressure/*`), `mem_avail_mb=`, `listen=` (distinct listening TCP ports) and `new=` (ports that were not listening in the previous sample, `-` for none). A value the host does not offer is `NA`. `MEASURE_PROC` and `MEASURE_INTERVAL` override the `/proc` root and the pause (for tests). Start it before the burst, e.g. `nohup measure.sh 3600 /tmp/burst.log &`. |
| `toolcache-python.sh [series]` | inside the container, as root | Fills `<tool cache>/Python/<x.y.z>/x64` (series default `3.12`) from `uv` in every cache named by a runner's `.env`, so `actions/setup-python` finds a cache hit on Debian 13. See the script's header for why. |
| `add-concurrency.py <workflow.yml>…` | operator's Mac | Inserts a top-level `concurrency:` block before `jobs:` in each workflow file, after checking the YAML parses and `jobs` is unchanged. Needs PyYAML. |
| `ci-usage-audit.py [days]` | operator's Mac | Read-only. Job minutes per repo/workflow/job over the last N days (default 14), for the repositories found in git remotes under `~/Development`. |
| `ci-impact-report.py [days_after] [days_before]` | operator's Mac | Read-only. Hosted vs self-hosted cost, failure rate and queue time around the cutover. Reads `CI_REPOS`. |
| `ci-timing-report.py [--days 7] [--end YYYY-MM-DD] [--repos a,b] [--dry-run-budget]` | operator's Mac | Read-only. The weekly CI timing report: PR CI time, queue wait vs execution, bottleneck jobs and steps, per repo and per host, with the trend against last week, and the waste: push-to-main runs and the ones that retested a tree already green on a PR (same rule as `.github/actions/tree-tested`), PR runs per merged PR and the failed or cancelled share, and the CI pool's (label `pool`) peak concurrent jobs against the runners online with the queue wait at the peaks. Reads the Actions runs of every non-archived org repository, caches settled days and jobs under `~/.cache/airia-ci/ci-timing/` (`CI_TIMING_CACHE`), writes `report-<date>.md/.json` and weekly summaries under `~/.local/share/airia-ci/ci-timing/` (`CI_TIMING_STATE`). Reads `CI_RUNNER_HOSTS`, optionally `CI_TIMING_REPOS`. Refuses to start below 1500 API calls left and stops below 500. The method is `.claude/skills/ci-timing-analysis/SKILL.md`. |

The container's scripts, in order, on a new container: `provision.sh`, then `register.sh` once per repository (it also sets each new runner's own tool cache), then `toolcache-python.sh`. Use `gh` logged in as an org admin for `register.sh` (see below). `provision.sh` and `toolcache-python.sh` are not pushed by any script yet: the operator copies each into the container and runs it as root (the current model is described in [POLICY.md](POLICY.md#how-a-change-reaches-the-pool)).

## The env file

`register.sh` and `ci-impact-report.py` read host values from `~/.config/airia-ci/runners.env`, or from the file named by `$AIRIA_CI_RUNNERS_ENV`. One `KEY=value` per line. A variable already in the environment wins in `ci-impact-report.py`.

```
THOR_SSH=user@proxmox-host
THOR_CT=100
CI_REPOS=owner/repo-one owner/repo-two
CI_RUNNER_HOSTS=prefix-a=host-a prefix-b=host-b
CI_TIMING_REPOS=owner/repo-one owner/repo-two
```

- `THOR_SSH`: the SSH target of the Proxmox host (`register.sh`).
- `THOR_CT`: the container id on that host (`register.sh`).
- `CI_REPOS`: space-separated `owner/repo` list (`ci-impact-report.py`).
- `CI_RUNNER_HOSTS`: space-separated `prefix=label`: which `runner_name` prefix is which host, for the pool's shared label (`ci-timing-report.py`). Required for a real run.
- `CI_TIMING_REPOS`: optional space-separated `owner/repo` list that replaces the organisation's repository list (`ci-timing-report.py`).

The values above are placeholders. The real file stays on the operator's Mac and is never committed.

## Registration

Registering a runner needs a registration token, and creating one needs an org-admin credential. Run `register.sh` with a `gh` login that has it. The script fetches a fresh single-use token per runner and pipes it over stdin through `ssh` into `add-runner.sh`; it never appears in argv, a file, or the output (`register.sh` also filters lines containing `token` or `secret`).

## The loose originals

The files this directory replaces are still loose in `~/Development` on the operator's Mac: `ct144-provision.sh`, `ct144-add-runner.sh`, `ct144-register.sh`, `ct144-toolcache-python.sh`, `add-concurrency.py`, `ci-usage-audit.py`, `ci-impact-report.py`. They are superseded by the files here. The operator removes them (the last item of Issue #29); this repository cannot.
