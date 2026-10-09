#!/bin/bash
# Install git hooks for open-brain development
# Run this once after cloning the repository.
#
# Hooks go into the directory git actually runs hooks from
# (`git rev-parse --git-path hooks`, which honours core.hooksPath). When that
# directory lies outside this repository's git directory - a global
# core.hooksPath such as ~/.githooks, or the tracked .githooks/ - nothing is
# written there: the fleet's global pre-push and the tracked .githooks/pre-push
# both run scripts/dev/preflight.sh already.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Support both regular repos (.git dir) and git worktrees (.git file pointing elsewhere).
# The absolute path format keeps the results independent of the caller's directory.
GIT_COMMON_DIR="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)"
HOOKS_DIR="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-path hooks)"

case "$HOOKS_DIR/" in
    "$GIT_COMMON_DIR"/*) ;;
    *)
        echo "core.hooksPath points to $HOOKS_DIR, outside this repository's git directory."
        echo "No hooks installed there. The fleet's global pre-push (~/.githooks/pre-push) and"
        echo "the tracked .githooks/pre-push run scripts/dev/preflight.sh (the toolchain check)."
        echo "The pre-commit test run is not installed; run 'uv run pytest -m \"not integration\"' in python/ yourself."
        exit 0
        ;;
esac

mkdir -p "$HOOKS_DIR"

# Marker that identifies hooks written by this installer.
MARKER="Installed by scripts/install-hooks.sh"

echo "Installing pre-commit hook..."

if [ -f "$HOOKS_DIR/pre-commit" ] && ! grep -q "pytest" "$HOOKS_DIR/pre-commit"; then
    cp "$HOOKS_DIR/pre-commit" "$HOOKS_DIR/pre-commit.backup"
    echo "Backed up existing pre-commit hook to pre-commit.backup"
fi

cat > "$HOOKS_DIR/pre-commit" << 'EOF'
#!/bin/bash
# pre-commit hook: run fast test suite before every commit
# Skips integration tests that require external services (Postgres, Voyage API)

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"

echo "Running test suite (not integration)..."
cd "$REPO_ROOT/python" && uv run pytest -m "not integration" -q --tb=short

echo "Tests passed."
EOF

chmod +x "$HOOKS_DIR/pre-commit"

echo "Done. Pre-commit hook installed at $HOOKS_DIR/pre-commit"
echo "On every commit, 'uv run pytest -m \"not integration\"' will run automatically."

echo "Installing pre-push hook..."

# An existing pre-push hook that this installer did not write keeps running:
# it moves to pre-push.foreign and the installed hook runs it first.
if [ -f "$HOOKS_DIR/pre-push" ] && ! grep -q "$MARKER" "$HOOKS_DIR/pre-push"; then
    if [ -e "$HOOKS_DIR/pre-push.foreign" ]; then
        echo "ERROR: $HOOKS_DIR/pre-push.foreign already exists; merge it with $HOOKS_DIR/pre-push by hand." >&2
        exit 1
    fi
    mv "$HOOKS_DIR/pre-push" "$HOOKS_DIR/pre-push.foreign"
    echo "Moved the existing pre-push hook to pre-push.foreign; it runs before the toolchain check."
fi

cat > "$HOOKS_DIR/pre-push" << 'EOF'
#!/bin/bash
# pre-push hook. Installed by scripts/install-hooks.sh.
# Runs an existing foreign hook (pre-push.foreign) first with git's ref list on
# stdin, then the pushed checkout's scripts/dev/preflight.sh (toolchain check).

set -uo pipefail

HOOK_DIR="$(cd "$(dirname "$0")" && pwd)"
FOREIGN="$HOOK_DIR/pre-push.foreign"

if [ -x "$FOREIGN" ]; then
    REFS="$(mktemp "${TMPDIR:-/tmp}/pre-push-refs.XXXXXX")" || exit 1
    trap 'rm -f "$REFS"' EXIT
    cat > "$REFS"
    status=0
    "$FOREIGN" "$@" < "$REFS" || status=$?
    if [ "$status" -ne 0 ]; then
        echo "pre-push: chained hook $FOREIGN failed (exit $status); push blocked." >&2
        exit "$status"
    fi
fi

PREFLIGHT="$(git rev-parse --show-toplevel)/scripts/dev/preflight.sh"
if [ ! -f "$PREFLIGHT" ]; then
    echo "pre-push: no scripts/dev/preflight.sh in this checkout; toolchain check skipped."
    exit 0
fi

bash "$PREFLIGHT" "$@" < /dev/null
EOF

chmod +x "$HOOKS_DIR/pre-push"

echo "Done. Pre-push hook installed at $HOOKS_DIR/pre-push"
echo "On every push, scripts/dev/preflight.sh runs the toolchain version check."
