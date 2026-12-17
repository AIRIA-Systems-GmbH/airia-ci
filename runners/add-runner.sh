#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AIRIA Systems GmbH
# SPDX-License-Identifier: Apache-2.0
#
# Usage: add-runner.sh <owner/repo> <index> [labels] [lane]   (the token on stdin)
# [lane] is the runner's pool-wide port lane index (0..11); without it no lane is set.
# Run as root inside the container; register.sh pushes it there and calls it.
# Installs one actions-runner instance into /home/runner/r-<slug>-<index>.
# Persistent (NOT --ephemeral): see runners/POLICY.md.
set -euo pipefail
REPO="$1"; IDX="$2"; LABELS="${3:-pool,thor,linux,x64}"; LANE="${4:-}"
# Token is read from stdin so it never appears in argv / ps / shell history.
read -r TOKEN
SLUG="$(echo "$REPO" | tr '/' '-' | tr '[:upper:]' '[:lower:]')"
RUNNER_HOME="${RUNNER_HOME:-/home/runner}"
TARBALL="${RUNNER_TARBALL:-/root/actions-runner.tar.gz}"
DIR="${RUNNER_HOME}/r-${SLUG}-${IDX}"

if [ -d "$DIR" ]; then echo "SKIP: $DIR exists"; exit 0; fi

# Refuse a lane before anything is registered: config.sh registers the runner on GitHub, and a
# refusal after it would leave a registered runner with no service.
if [ -n "$LANE" ]; then "$(dirname "$0")/set-portlane.sh" --check "$DIR" "$LANE"; fi

mkdir -p "$DIR" && cd "$DIR"
if [ ! -f "$TARBALL" ]; then
  URL=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
        | jq -r '.assets[] | select(.name | test("actions-runner-linux-x64-[0-9.]+\\.tar\\.gz$")) | .browser_download_url' | head -1)
  echo "downloading $URL"
  curl -fsSL -o "$TARBALL" "$URL"
fi
tar xzf "$TARBALL" -C "$DIR"
chown -R runner:runner "$DIR"

sudo -u runner "$DIR/config.sh" \
  --url "https://github.com/${REPO}" \
  --token "$TOKEN" \
  --name "thor-${IDX}" \
  --labels "$LABELS" \
  --work "_work" \
  --unattended --replace

# Its own tool cache, set in .env before the service first starts (register.sh pushes the script).
"$(dirname "$0")/set-toolcache.sh" "$DIR"

# Its own port lane (#53), when the caller names one. The lane index is pool-wide, not the
# per-repository <index> above: two repositories both have a runner 1.
if [ -n "$LANE" ]; then "$(dirname "$0")/set-portlane.sh" "$DIR" "$LANE"; fi

cd "$DIR" && ./svc.sh install runner
./svc.sh start
echo "INSTALLED $DIR"
