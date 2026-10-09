#!/usr/bin/env bash
# Pre-push preflight for this repository: block the push when a toolchain
# declaration is older than the latest release (the library-core toolchains
# standard).
#
# The fleet hook ~/.githooks/pre-push runs this script when present;
# .githooks/pre-push delegates here for clones with core.hooksPath=.githooks,
# and scripts/install-hooks.sh installs a delegating hook into a repo-local
# hooks directory. It never reads stdin.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

status=0
output="$(python3 .agents/standards/toolchains/scripts/check_toolchain_versions.py </dev/null 2>&1)" || status=$?
if [ "$status" -ne 0 ]; then
  echo "preflight: toolchains check failed (exit $status)" >&2
  printf '%s\n' "$output" >&2
  exit "$status"
fi
echo "preflight: toolchains check passed."
