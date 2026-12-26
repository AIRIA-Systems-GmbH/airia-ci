# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
"""One attempt at the review with one Console API key, by calling `claude -p` directly (airia-ci#142).

API credit can exclude runs started by claude-code-action, so this does what that action did for the review: it
checks who started the run, installs the CLI when the runner has none, takes the checkout's Claude configuration from
the base branch, and writes the run's messages as an execution file.

The key (API_KEY) is taken out of this process's environment first and goes into the environment of `claude` only,
whose commands inherit it. It is masked in everything written or printed. Outputs: `settled=true` when the run answered,
or failed after the model had answered (a review is never paid twice); `execution-file`; `claude-version`. Nothing is
set when the credential was refused or not used, or the run ended before any model answer (Claude Code could not start),
so the next one is tried.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_limit import cost_line, failure_texts, last_result, outcome  # noqa: E402

# What Claude Code loads from a checkout, and claude-code-action v1 therefore takes from the base branch: a PR's own
# hooks, `env` block, `apiKeyHelper` or MCP servers could otherwise read the key or send it elsewhere.
CONFIG = (".claude", ".mcp.json", ".claude.json", ".gitmodules", ".ripgreprc", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md",
          ".husky")
PR_COPY = ".claude-pr"
# Never handed on: another credential or endpoint, code or certificates loaded into the CLI, the job's OIDC identity.
DROPPED_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "ACTIONS_ID_TOKEN_REQUEST_")
DROPPED = {"LD_PRELOAD", "BASH_ENV", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS", "NODE_TLS_REJECT_UNAUTHORIZED", "PROMPT"}


class Unused(Exception):
    """The key cannot be used with the protections the action gives; the text says why."""


def git(*args: str) -> str:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True, text=True).stdout


def base_ref() -> str:
    """The PR's base branch as the full checkout has it."""
    base = os.environ.get("GITHUB_BASE_REF")
    ref = f"refs/remotes/origin/{base}"
    if not base or subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], capture_output=True).returncode:
        raise Unused("the checkout has no base branch to take the Claude configuration from")
    return ref


def require_writer() -> None:
    """The action's own rule: a person with write access started this run."""
    call = f"repos/{os.environ['GITHUB_REPOSITORY']}/collaborators/{os.environ.get('GITHUB_ACTOR')}/permission"
    p = subprocess.run(["gh", "api", call, "--jq", "[.permission, .user.type] | join(\" \")"], capture_output=True, text=True)
    if p.returncode or p.stdout.split() not in (["admin", "User"], ["write", "User"]):
        raise Unused("whoever started this run is not known to be a person with write access")


def executable(work: Path) -> str:
    """The runner's cached CLI, else one installed for this job (GitHub's runners have no cache)."""
    if path := os.environ.get("CLAUDE_PATH"):
        return path
    claude = work / "home/.local/bin/claude"
    if not claude.exists():
        script = work / "install.sh"
        (work / "home").mkdir(parents=True, exist_ok=True)
        for command in (["curl", "-fsSL", "https://claude.ai/install.sh", "-o", str(script)], ["bash", str(script)]):
            if subprocess.run(command, env={**os.environ, "HOME": str(work / "home")}, capture_output=True).returncode:
                raise Unused("Claude Code could not be installed")
    return str(claude)


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def configure_from(ref: str) -> None:
    """Make the checkout's Claude configuration exactly what `ref` has; the index stays the PR head's."""
    for name in CONFIG:
        remove(Path(name))
    if tracked := git("ls-tree", "--name-only", ref, "--", *CONFIG).splitlines():
        git("checkout", "-q", ref, "--", *tracked)
    git("reset", "-q")


def use_base_configuration(ref: str) -> None:
    """The base branch's configuration, with the PR's own kept in .claude-pr/ for the reviewer to read."""
    remove(Path(PR_COPY))
    for name in CONFIG:
        source, copy = Path(name), Path(PR_COPY) / name
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, copy, symlinks=True)
        elif source.is_symlink() or source.exists():
            copy.parent.mkdir(exist_ok=True)
            shutil.copy2(source, copy, follow_symlinks=False)
    try:
        configure_from(ref)
    except subprocess.CalledProcessError as exc:
        use_pr_configuration()
        raise Unused("the base branch's Claude configuration could not be restored") from exc


def use_pr_configuration() -> None:
    """Undo it, so that the next attempt (or claude-code-action) finds the PR's own files."""
    configure_from("HEAD")
    remove(Path(PR_COPY))


def environment(key: str, work: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED_PREFIXES) and k not in DROPPED}
    return {**env,
            "ANTHROPIC_API_KEY": key,
            # Said rather than left to the default, so that a .env file in the checkout cannot say otherwise.
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
            # Not the runner's ~/.claude: an earlier job on a persistent runner could have left settings there.
            "CLAUDE_CONFIG_DIR": str(work / "config"),
            # Off: with "1" Claude Code does not start on a runner without bubblewrap. It means that the commands Claude
            # runs can read the key, as they can read the login token under claude-code-action, which turns this on only
            # for `allowed_non_write_users` (not used here): only a person with write access can start the run. Said
            # rather than left out, so that a file in the checkout cannot decide it.
            "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "0",
            "DISABLE_AUTOUPDATER": "1",
            "GITHUB_TOKEN": os.environ["GH_TOKEN"]}


def messages(stdout: str) -> list[dict]:
    found = []
    for line in stdout.split("\n"):  # not splitlines(): a message may hold U+2028 unescaped
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            found.append(message)
    return found


def print_error(text: str) -> None:
    for line in text.splitlines()[-10:]:
        print("claude: " + line.replace("##[", "# ["))


def review(claude: str, key: str, work: Path) -> list[dict]:
    """Run the review and return its messages, the key masked. The model's text is never printed."""
    command = [claude, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
               "--model", os.environ["MODEL"], "--settings", os.environ["SETTINGS"]]
    try:
        p = subprocess.run(command, input=os.environ["PROMPT"], env=environment(key, work), capture_output=True, text=True,
                           errors="replace")
    except OSError as exc:  # no such file, not executable: a traceback here would skip the login token's step
        p = subprocess.CompletedProcess(command, 127, "", str(exc))
    msgs = messages(p.stdout.replace(key, "***"))
    if not last_result(msgs):
        # The output only when it holds no messages: those are the model's text, and a review that mentions a rate
        # limit would read as a refused credential and be paid twice.
        said = (p.stderr or ("" if msgs else p.stdout)).replace(key, "***").strip()
        print(f"Claude exited {p.returncode} without a result:")
        print_error(said)
        msgs.append({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": said})
    elif outcome(msgs) == "no-answer":
        print(f"Claude exited {p.returncode} before any model answer:")
        print_error("\n".join(failure_texts(msgs)))
    return msgs


def main() -> int:
    key, name = os.environ.pop("API_KEY"), os.environ["CREDENTIAL"]
    work = Path(os.environ["RUNNER_TEMP"]) / "claude-direct"
    work.mkdir(exist_ok=True)
    try:
        ref = base_ref()
        require_writer()
        claude = executable(work)
        use_base_configuration(ref)
    except Unused as why:
        print(f"::warning title=API key not used::{name} was not used: {why}. The next credential is tried.")
        return 0
    msgs = review(claude, key, work)
    init = next((m for m in msgs if m.get("subtype") == "init"), {})
    print(f"Claude Code {init.get('claude_code_version')}, model {init.get('model')}")
    print(cost_line(msgs, name))
    unsettled = {"refused": "was refused (credit used up, usage limit or login)",
                 "no-answer": "got no answer from the model (Claude Code did not start, or its first request failed)"}
    if why := unsettled.get(outcome(msgs)):
        print(f"{name} {why}: the next credential is tried.")
        use_pr_configuration()
        return 0
    execution = Path(os.environ["RUNNER_TEMP"]) / f"claude-execution-{name}.json"
    execution.write_text(json.dumps(msgs))
    with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
        fh.write(f"settled=true\nexecution-file={execution}\nclaude-version={init.get('claude_code_version', '')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
