#!/bin/bash
# Test: install-hooks.sh installs the pre-commit hook (pytest) and a pre-push
# hook into the hooks directory git actually uses, and the tracked pre-push
# entry points (scripts/dev/preflight.sh, .githooks/pre-push) run the toolchain
# check.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_HOOKS="$SCRIPT_DIR/install-hooks.sh"

fail() {
    echo "FAIL: $*"
    exit 1
}

echo "=== Test: install-hooks.sh exists ==="
if [ ! -f "$INSTALL_HOOKS" ]; then
    fail "scripts/install-hooks.sh does not exist"
fi
echo "PASS: scripts/install-hooks.sh exists"

echo "=== Test: install-hooks.sh is executable ==="
if [ ! -x "$INSTALL_HOOKS" ]; then
    fail "scripts/install-hooks.sh is not executable"
fi
echo "PASS: scripts/install-hooks.sh is executable"

echo "=== Test: install-hooks.sh references pytest ==="
if ! grep -q 'pytest' "$INSTALL_HOOKS"; then
    fail "install-hooks.sh does not reference pytest"
fi
echo "PASS: install-hooks.sh references pytest"

echo "=== Test: install-hooks.sh references 'not integration' marker ==="
if ! grep -q 'not integration' "$INSTALL_HOOKS"; then
    fail "install-hooks.sh does not skip integration tests"
fi
echo "PASS: install-hooks.sh skips integration tests"


# --- Pre-push: exercised in throwaway git repositories -----------------------

REPO_SRC="$(cd "$SCRIPT_DIR/.." && pwd)"

# A caller inside a git hook may export these; the sandbox repositories must
# not inherit them.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT
SANDBOX="$(cd "$SANDBOX" && pwd -P)"

# Isolate the sandbox from the host's git configuration: a global
# core.hooksPath (fleet hosts set ~/.githooks) would change where hooks go.
: > "$SANDBOX/gitconfig-empty"
export GIT_CONFIG_GLOBAL="$SANDBOX/gitconfig-empty"
export GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid

echo "=== Test: the tracked pre-push entry points are executable ==="
[ -x "$REPO_SRC/scripts/dev/preflight.sh" ] || fail "scripts/dev/preflight.sh is missing or not executable"
[ -x "$REPO_SRC/.githooks/pre-push" ] || fail ".githooks/pre-push is missing or not executable"
echo "PASS: scripts/dev/preflight.sh and .githooks/pre-push are executable"

# A stub `ccore` first on PATH stands in for `ccore toolchains check`: the test
# controls its exit code, and it reports its arguments, cwd and stdin.
mkdir -p "$SANDBOX/bin"
cat > "$SANDBOX/bin/ccore" << 'EOF'
#!/usr/bin/env bash
echo "stub-checker-output cwd=$(pwd) args=[$*] stdin=[$(cat)]"
exit "${STUB_CHECKER_EXIT:-0}"
EOF
chmod +x "$SANDBOX/bin/ccore"
export PATH="$SANDBOX/bin:$PATH"

# Build a sandbox repository with the same layout as this one: the installer,
# the tracked preflight and .githooks/pre-push.
make_sandbox_repo() {
    local repo="$1"
    mkdir -p "$repo/scripts/dev" "$repo/.githooks"
    git -C "$repo" init -q
    cp "$INSTALL_HOOKS" "$repo/scripts/install-hooks.sh"
    cp "$REPO_SRC/scripts/dev/preflight.sh" "$repo/scripts/dev/preflight.sh"
    cp "$REPO_SRC/.githooks/pre-push" "$repo/.githooks/pre-push"
}

hooks_dir_of() {
    git -C "$1" rev-parse --path-format=absolute --git-path hooks
}

# Run a hook the way git does: from the top level of the working tree, with
# the remote name and URL as arguments and the ref list on stdin.
REFS_LINE="refs/heads/main 1111111111111111111111111111111111111111 refs/heads/main 0000000000000000000000000000000000000000"
run_hook() {
    local repo="$1" hook="$2"
    (cd "$repo" && printf '%s\n' "$REFS_LINE" | "$hook" origin https://example.invalid/repo.git)
}

expect_exit() {
    local want="$1" log="$2"
    shift 2
    local got=0
    "$@" > "$log" 2>&1 || got=$?
    [ "$got" -eq "$want" ] || { cat "$log"; fail "expected exit $want, got $got: $*"; }
}

# --- preflight.sh ------------------------------------------------------------

REPO="$SANDBOX/repo"
make_sandbox_repo "$REPO"

echo "=== Test: preflight.sh exits with the checker's code and never reads stdin ==="
for code in 0 1 2; do
    STUB_CHECKER_EXIT=$code expect_exit "$code" "$SANDBOX/preflight-$code.log" \
        run_hook "$REPO" "$REPO/scripts/dev/preflight.sh"
done
grep -q 'stub-checker-output' "$SANDBOX/preflight-1.log" || { cat "$SANDBOX/preflight-1.log"; fail "preflight did not print the checker output on failure"; }
grep -q 'stdin=\[\]' "$SANDBOX/preflight-1.log" || { cat "$SANDBOX/preflight-1.log"; fail "the checker received the hook's stdin"; }
grep -q 'args=\[toolchains check\]' "$SANDBOX/preflight-1.log" || { cat "$SANDBOX/preflight-1.log"; fail "preflight did not run ccore toolchains check"; }
echo "PASS: preflight.sh propagates exit 0/1/2, prints the output on failure, gives the checker no stdin"

echo "=== Test: preflight.sh runs the check from the repository root ==="
mkdir -p "$REPO/python/sub"
(cd "$REPO/python/sub" && STUB_CHECKER_EXIT=1 bash "$REPO/scripts/dev/preflight.sh" < /dev/null) \
    > "$SANDBOX/preflight-subdir.log" 2>&1 || true
grep -q "stub-checker-output cwd=$REPO " "$SANDBOX/preflight-subdir.log" \
    || { cat "$SANDBOX/preflight-subdir.log"; fail "the check did not run from the repository root"; }
echo "PASS: the check runs from the repository root"

echo "=== Test: .githooks/pre-push delegates to preflight.sh ==="
STUB_CHECKER_EXIT=0 expect_exit 0 "$SANDBOX/githooks-0.log" run_hook "$REPO" "$REPO/.githooks/pre-push"
STUB_CHECKER_EXIT=2 expect_exit 2 "$SANDBOX/githooks-2.log" run_hook "$REPO" "$REPO/.githooks/pre-push"
echo "PASS: .githooks/pre-push passes and fails with the check"

# --- install-hooks.sh into a repo-local hooks directory ----------------------

HOOKS_DIR="$(hooks_dir_of "$REPO")"

echo "=== Test: install-hooks.sh installs executable hooks into the resolved hooks dir ==="
bash "$REPO/scripts/install-hooks.sh" > "$SANDBOX/install.log" 2>&1 \
    || { cat "$SANDBOX/install.log"; fail "install-hooks.sh exited non-zero"; }
[ -x "$HOOKS_DIR/pre-push" ] || fail "no executable pre-push hook at $HOOKS_DIR/pre-push"
[ -x "$HOOKS_DIR/pre-commit" ] || fail "no executable pre-commit hook at $HOOKS_DIR/pre-commit"
echo "PASS: pre-commit and pre-push installed and executable"

echo "=== Test: the installed pre-push propagates the check result ==="
STUB_CHECKER_EXIT=0 expect_exit 0 "$SANDBOX/push-0.log" run_hook "$REPO" "$HOOKS_DIR/pre-push"
STUB_CHECKER_EXIT=1 expect_exit 1 "$SANDBOX/push-1.log" run_hook "$REPO" "$HOOKS_DIR/pre-push"
grep -q 'stub-checker-output' "$SANDBOX/push-1.log" || { cat "$SANDBOX/push-1.log"; fail "pre-push did not print the checker output"; }
STUB_CHECKER_EXIT=2 expect_exit 2 "$SANDBOX/push-2.log" run_hook "$REPO" "$HOOKS_DIR/pre-push"
echo "PASS: installed pre-push passes on 0 and blocks with exit 1 and 2"

echo "=== Test: git push runs the installed pre-push ==="
git init -q --bare "$SANDBOX/remote.git"
git -C "$REPO" add -A
git -C "$REPO" commit -q --no-verify -m init
git -C "$REPO" remote add origin "$SANDBOX/remote.git"
if STUB_CHECKER_EXIT=1 git -C "$REPO" push -q origin HEAD:refs/heads/main > "$SANDBOX/gitpush-1.log" 2>&1; then
    cat "$SANDBOX/gitpush-1.log"; fail "git push succeeded although the check failed"
fi
grep -q 'stub-checker-output' "$SANDBOX/gitpush-1.log" || { cat "$SANDBOX/gitpush-1.log"; fail "git push did not run the check"; }
STUB_CHECKER_EXIT=0 git -C "$REPO" push -q origin HEAD:refs/heads/main > "$SANDBOX/gitpush-0.log" 2>&1 \
    || { cat "$SANDBOX/gitpush-0.log"; fail "git push failed although the check passed"; }
echo "PASS: a real git push is blocked by a failing check and passes a clean one"

echo "=== Test: pre-push skips when the pushed checkout has no preflight.sh ==="
mv "$REPO/scripts/dev/preflight.sh" "$SANDBOX/preflight.sh.aside"
STUB_CHECKER_EXIT=1 expect_exit 0 "$SANDBOX/push-nopreflight.log" run_hook "$REPO" "$HOOKS_DIR/pre-push"
grep -q 'toolchain check skipped' "$SANDBOX/push-nopreflight.log" || { cat "$SANDBOX/push-nopreflight.log"; fail "no skip note printed"; }
[ "$(wc -l < "$SANDBOX/push-nopreflight.log")" -eq 1 ] || { cat "$SANDBOX/push-nopreflight.log"; fail "skip note is not one line"; }
mv "$SANDBOX/preflight.sh.aside" "$REPO/scripts/dev/preflight.sh"
echo "PASS: an older checkout without preflight.sh is not blocked"

# --- Foreign pre-push hook is chained ----------------------------------------

echo "=== Test: a foreign pre-push hook is chained with the original stdin ==="
REPO2="$SANDBOX/repo2"
make_sandbox_repo "$REPO2"
HOOKS_DIR2="$(hooks_dir_of "$REPO2")"
mkdir -p "$HOOKS_DIR2"
cat > "$HOOKS_DIR2/pre-push" << EOF
#!/bin/sh
echo "foreign-hook args=\$*"
cat > "$SANDBOX/foreign-stdin"
exit "\${FOREIGN_EXIT:-0}"
EOF
chmod +x "$HOOKS_DIR2/pre-push"
bash "$REPO2/scripts/install-hooks.sh" > "$SANDBOX/install2.log" 2>&1 \
    || { cat "$SANDBOX/install2.log"; fail "install-hooks.sh exited non-zero (repo2)"; }
grep -q 'foreign-hook' "$HOOKS_DIR2/pre-push.foreign" 2>/dev/null || fail "the foreign hook was not kept as pre-push.foreign"
STUB_CHECKER_EXIT=0 expect_exit 0 "$SANDBOX/chain-0.log" run_hook "$REPO2" "$HOOKS_DIR2/pre-push"
grep -q 'foreign-hook args=origin https://example.invalid/repo.git' "$SANDBOX/chain-0.log" \
    || { cat "$SANDBOX/chain-0.log"; fail "the foreign hook did not run with git's arguments"; }
[ "$(cat "$SANDBOX/foreign-stdin")" = "$REFS_LINE" ] || fail "the foreign hook did not receive the ref list on stdin"
grep -q 'preflight: toolchains check passed' "$SANDBOX/chain-0.log" || { cat "$SANDBOX/chain-0.log"; fail "the check did not run after the foreign hook"; }
STUB_CHECKER_EXIT=1 expect_exit 1 "$SANDBOX/chain-1.log" run_hook "$REPO2" "$HOOKS_DIR2/pre-push"
grep -q 'stdin=\[\]' "$SANDBOX/chain-1.log" || { cat "$SANDBOX/chain-1.log"; fail "the check after the foreign hook did not block or saw stdin"; }
echo "PASS: foreign hook runs first with the ref list, then the check"

echo "=== Test: a failing foreign hook blocks the push before the check ==="
FOREIGN_EXIT=3 STUB_CHECKER_EXIT=0 expect_exit 3 "$SANDBOX/chain-3.log" run_hook "$REPO2" "$HOOKS_DIR2/pre-push"
if grep -q 'stub-checker-output\|preflight:' "$SANDBOX/chain-3.log"; then
    cat "$SANDBOX/chain-3.log"; fail "the check ran although the foreign hook failed"
fi
echo "PASS: the foreign hook's failure blocks the push with its exit code"

echo "=== Test: the foreign hook still runs when the checkout has no preflight.sh ==="
rm "$REPO2/scripts/dev/preflight.sh"
FOREIGN_EXIT=4 expect_exit 4 "$SANDBOX/chain-nopreflight.log" run_hook "$REPO2" "$HOOKS_DIR2/pre-push"
echo "PASS: the foreign hook is enforced on older checkouts too"

echo "=== Test: re-installing keeps the foreign hook and does not chain our own ==="
cp "$HOOKS_DIR2/pre-push.foreign" "$SANDBOX/foreign-before"
bash "$REPO2/scripts/install-hooks.sh" > /dev/null 2>&1 || fail "second install-hooks.sh run exited non-zero"
cmp -s "$HOOKS_DIR2/pre-push.foreign" "$SANDBOX/foreign-before" || fail "re-installing changed pre-push.foreign"
grep -q 'foreign-hook' "$HOOKS_DIR2/pre-push" && fail "re-installing replaced our hook with the foreign one"
echo "PASS: re-install is idempotent"

# --- core.hooksPath outside the repository's git directory -------------------

echo "=== Test: a global core.hooksPath gets no hooks written ==="
REPO3="$SANDBOX/repo3"
make_sandbox_repo "$REPO3"
mkdir -p "$SANDBOX/globalhooks"
printf '[core]\n\thooksPath = %s\n' "$SANDBOX/globalhooks" > "$SANDBOX/gitconfig-global"
GIT_CONFIG_GLOBAL="$SANDBOX/gitconfig-global" bash "$REPO3/scripts/install-hooks.sh" > "$SANDBOX/install3.log" 2>&1 \
    || { cat "$SANDBOX/install3.log"; fail "install-hooks.sh exited non-zero (global hooksPath)"; }
[ -z "$(ls -A "$SANDBOX/globalhooks")" ] || fail "install-hooks.sh wrote into the global hooks dir"
[ ! -e "$REPO3/.git/hooks/pre-push" ] || fail "install-hooks.sh wrote an inert .git/hooks/pre-push"
[ ! -e "$REPO3/.git/hooks/pre-commit" ] || fail "install-hooks.sh wrote an inert .git/hooks/pre-commit"
grep -q 'scripts/dev/preflight.sh' "$SANDBOX/install3.log" || { cat "$SANDBOX/install3.log"; fail "no note about the global pre-push"; }
echo "PASS: nothing written outside the repository's git dir; the note names preflight.sh"

echo "=== Test: core.hooksPath=.githooks leaves the tracked hook untouched ==="
REPO4="$SANDBOX/repo4"
make_sandbox_repo "$REPO4"
git -C "$REPO4" config core.hooksPath .githooks
cp "$REPO4/.githooks/pre-push" "$SANDBOX/githooks-before"
bash "$REPO4/scripts/install-hooks.sh" > "$SANDBOX/install4.log" 2>&1 \
    || { cat "$SANDBOX/install4.log"; fail "install-hooks.sh exited non-zero (.githooks)"; }
cmp -s "$REPO4/.githooks/pre-push" "$SANDBOX/githooks-before" || fail "install-hooks.sh overwrote .githooks/pre-push"
[ ! -e "$REPO4/.githooks/pre-commit" ] || fail "install-hooks.sh wrote into the tracked .githooks"
echo "PASS: the tracked .githooks stays untouched"

echo ""
echo "All tests passed."
