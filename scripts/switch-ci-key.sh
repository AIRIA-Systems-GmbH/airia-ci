#!/bin/bash
# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
# Point every GitHub repo's ANTHROPIC_API_KEY secret at one of Andrea's two Anthropic Console API keys,
# read from 1Password. The Claude review and respond jobs (airia-ci) bill to that key's Console organization.
# Each organization gets its plan's monthly API credit.
#
# The split (Andrea, 2026-11-09), applied when no option is given:
#   agile42 key: every AIRIA-Systems-GmbH and agile42 repo, plus the agile42 projects under tumma72 (AGILE42_REPOS)
#   private key: every other tumma72 repo
# When one key runs out of credit, move repos to the other one: --all-to <key> moves every repo, and
# --repo OWNER/NAME --to <key> (repeatable) moves one repo. Running the script with no option restores the split.
#
# Usage:
#   switch-ci-key.sh [--all-to agile42|private] [--repo OWNER/NAME --to agile42|private]... [--dry-run]
#   switch-ci-key.sh --remove-oauth [--yes]
#
# --remove-oauth deletes CLAUDE_CODE_OAUTH_TOKEN and CLAUDE_CODE_OAUTH_TOKEN_FALLBACK, the subscription tokens
# the review used before 2026-11-09. It touches only repos that already have ANTHROPIC_API_KEY, so no repo is
# left without a credential. Without --yes it only lists what it would delete.
#
# Each key goes from `op read` straight into `gh secret set` on stdin: it is never printed, logged or
# written to disk. 1Password asks Andrea to approve each read. Every key the run needs is read and checked
# before any secret is set, so a bad ref changes nothing.
#
# Repos: every non-archived repo of the owners below that has ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN.
# A repo with neither does not run the Claude review and is skipped.
set -euo pipefail

usage="usage: switch-ci-key.sh [--all-to agile42|private] [--repo OWNER/NAME --to agile42|private]... [--dry-run]
       switch-ci-key.sh --remove-oauth [--yes]"

secret=ANTHROPIC_API_KEY
oauth_secrets=(CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN_FALLBACK)
owners=(AIRIA-Systems-GmbH agile42 tumma72)
# agile42 projects that live under tumma72 and still bill to the agile42 key.
AGILE42_REPOS=(tumma72/agile42-TCC)

# 1Password references (vault/item/field ids), overridable from the environment. agile42 is the
# "API Key" field of "Claude (AIRIA Systems)" in Private. private is the "API Key" field of
# "Claude (Private)" in Marion & Andrea.
ref_for() {
  case "$1" in
    agile42) printf '%s\n' "${CLAUDE_API_KEY_REF_AGILE42:-op://ld3qwkwirpucyk2wd5fgn62yqq/dspxyq5mtaojdcejymxgxv54qy/qiodjsk4svr4dwqinddvp7ccei}" ;;
    private) printf '%s\n' "${CLAUDE_API_KEY_REF_PRIVATE:-op://mvunhparvcuhy2kkbrbobmhqqu/kzkimcrs43lx6zsbmw4axzpo3u/2wopiecbyq7tzndl5ean3kkvhy}" ;;
  esac
}

check_key_name() {
  case "$1" in
    agile42|private) ;;
    *) echo "unknown key '$1' (agile42|private)" >&2; exit 2 ;;
  esac
}

all_to=""
overrides=""   # lines of "OWNER/NAME key"
dry_run=0
remove_oauth=0
yes=0
while [ $# -gt 0 ]; do
  case "$1" in
    --all-to) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; check_key_name "$2"; all_to="$2"; shift 2 ;;
    --repo)
      [ $# -ge 4 ] && [ "$3" = "--to" ] || { echo "--repo needs: --repo OWNER/NAME --to agile42|private" >&2; exit 2; }
      check_key_name "$4"; overrides="${overrides}$2 $4"$'\n'; shift 4 ;;
    --dry-run) dry_run=1; shift ;;
    --remove-oauth) remove_oauth=1; shift ;;
    --yes) yes=1; shift ;;
    *) echo "unknown option '$1'" >&2; echo "$usage" >&2; exit 2 ;;
  esac
done
if [ "$remove_oauth" -eq 1 ] && { [ -n "$all_to" ] || [ -n "$overrides" ] || [ "$dry_run" -eq 1 ]; }; then
  echo "--remove-oauth takes only --yes" >&2; exit 2
fi

# The repos that run the Claude review, with the names of their Claude secrets (space-separated).
repos=()
repo_secrets=()
for owner in "${owners[@]}"; do
  while read -r repo; do
    names="$(gh secret list -R "$repo" 2>/dev/null | awk '{print $1}' | grep -E '^(ANTHROPIC_API_KEY|CLAUDE_CODE_OAUTH_TOKEN(_FALLBACK)?)$' | tr '\n' ' ' || true)"
    case " $names " in
      *" $secret "*|*" CLAUDE_CODE_OAUTH_TOKEN "*) repos+=("$repo"); repo_secrets+=("$names") ;;
    esac
  done < <(gh repo list "$owner" -L 500 --no-archived --json nameWithOwner -q '.[].nameWithOwner' 2>/dev/null || true)
done
[ "${#repos[@]}" -gt 0 ] || { echo "STOP: no repo has $secret or CLAUDE_CODE_OAUTH_TOKEN" >&2; exit 1; }

if [ "$remove_oauth" -eq 1 ]; then
  failed=0
  for i in "${!repos[@]}"; do
    repo="${repos[$i]}"; names=" ${repo_secrets[$i]} "
    case "$names" in
      *" $secret "*) ;;
      *) echo "kept     $repo (no $secret yet)"; continue ;;
    esac
    for s in "${oauth_secrets[@]}"; do
      case "$names" in *" $s "*) ;; *) continue ;; esac
      if [ "$yes" -eq 0 ]; then echo "would delete $repo $s"; continue; fi
      if gh secret delete "$s" -R "$repo" >/dev/null; then echo "deleted  $repo $s"
      else echo "FAILED   $repo $s" >&2; failed=$((failed + 1)); fi
    done
  done
  [ "$yes" -eq 1 ] || echo "(nothing deleted: add --yes)"
  [ "$failed" -eq 0 ]
  exit
fi

key_for() {
  local repo="$1" line r
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    r="${line% *}"
    if [ "$r" = "$repo" ]; then printf '%s\n' "${line##* }"; return; fi
  done <<< "$overrides"
  if [ -n "$all_to" ]; then printf '%s\n' "$all_to"; return; fi
  for r in "${AGILE42_REPOS[@]}"; do
    if [ "$r" = "$repo" ]; then echo agile42; return; fi
  done
  case "$repo" in
    AIRIA-Systems-GmbH/*|agile42/*) echo agile42 ;;
    *) echo private ;;
  esac
}

# An override naming a repo that does not run the review is a typo, not a no-op.
while IFS= read -r line; do
  [ -n "$line" ] || continue
  found=0
  for repo in "${repos[@]}"; do [ "$repo" = "${line% *}" ] && found=1; done
  [ "$found" -eq 1 ] || { echo "STOP: --repo ${line% *} does not run the Claude review here" >&2; exit 1; }
done <<< "$overrides"

targets=()
need_agile42=0
need_private=0
for repo in "${repos[@]}"; do
  k="$(key_for "$repo")"
  targets+=("$k")
  if [ "$k" = agile42 ]; then need_agile42=1; else need_private=1; fi
done

if [ "$dry_run" -eq 1 ]; then
  for i in "${!repos[@]}"; do echo "would set ${repos[$i]} -> ${targets[$i]}"; done
  exit 0
fi

# Drop both values on every exit, including a failed read or a bad key.
trap 'unset key_agile42 key_private' EXIT
key_agile42=""
key_private=""
if [ "$need_agile42" -eq 1 ]; then key_agile42="$(op read "$(ref_for agile42)")"; fi
if [ "$need_private" -eq 1 ]; then key_private="$(op read "$(ref_for private)")"; fi

check_value() {
  case "$2" in
    sk-ant-oat*) echo "STOP: the $1 ref holds a Claude Code OAuth token, not an API key" >&2; return 1 ;;
    sk-ant-admin*) echo "STOP: the $1 ref holds an Admin API key, not an API key" >&2; return 1 ;;
    sk-ant-*) ;;
    *) echo "STOP: the $1 ref is not an Anthropic API key (expected the sk-ant- prefix)" >&2; return 1 ;;
  esac
}
bad=0
if [ "$need_agile42" -eq 1 ]; then check_value agile42 "$key_agile42" || bad=1; fi
if [ "$need_private" -eq 1 ]; then check_value private "$key_private" || bad=1; fi
[ "$bad" -eq 0 ] || exit 1

failed=0
for i in "${!repos[@]}"; do
  repo="${repos[$i]}"; k="${targets[$i]}"
  if [ "$k" = agile42 ]; then value="$key_agile42"; else value="$key_private"; fi
  if printf '%s' "$value" | gh secret set "$secret" -R "$repo" >/dev/null; then echo "set $repo -> $k"
  else echo "FAILED $repo -> $k" >&2; failed=$((failed + 1)); fi
done
unset value
echo "${#repos[@]} repos, $failed failed"
[ "$failed" -eq 0 ]
