#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
#
# Installs the local gate in this clone: fetches the pre-push hook and the
# ci-local-gate runner from airia-ci's main into the clone's git directory
# (shared by every worktree, never committed) and points core.hooksPath at them.
# From any checkout of the repository, logged in with `gh`:
#
#   bash <(gh api repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/hooks/install.sh \
#     -H 'Accept: application/vnd.github.raw')
#
# Run it again to update. It refuses when core.hooksPath already points
# somewhere else, since that directory's hooks would stop running; chain
# the two by hand then. HOWTO.md: "Run the gate before you push".
set -euo pipefail

REF=main
dir="$(cd "$(git rev-parse --git-common-dir)" && pwd)/airia-ci-hooks"
current="$(git config --get core.hooksPath || true)"
if [ -n "$current" ] && [ "$current" != "$dir" ]; then
  echo "install: core.hooksPath is already $current; its hooks would stop running. Call $dir/pre-push from there instead." >&2
  exit 2
fi

mkdir -p "$dir"
for f in pre-push ci-local-gate; do
  # Into a temporary name first: a failed download must not leave an empty hook that "passes".
  gh api "repos/AIRIA-Systems-GmbH/airia-ci/contents/templates/hooks/$f?ref=$REF" -H 'Accept: application/vnd.github.raw' > "$dir/$f.new"
  chmod +x "$dir/$f.new"
  mv "$dir/$f.new" "$dir/$f"
done
git config core.hooksPath "$dir"
echo "install: pre-push gate installed in $dir; declare the commands in .airia-ci/local-gate.toml"
