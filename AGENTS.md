# Agent Instructions

Work items for this project are hosted issues in the repository's Forgejo
tracker. Use `ccore tracker` (`list`, `show`, `create --body-file`, `update`,
`close`) and refer to them as `cognovis/open-brain#N`. Do not keep markdown TODO
lists or a parallel task tracker.

## Non-Interactive Shell Commands

**ALWAYS use non-interactive flags** with file operations to avoid hanging on confirmation prompts.

Shell commands like `cp`, `mv`, and `rm` may be aliased to include `-i` (interactive) mode on some systems, causing the agent to hang indefinitely waiting for y/n input.

**Use these forms instead:**
```bash
# Force overwrite without prompting
cp -f source dest           # NOT: cp source dest
mv -f source dest           # NOT: mv source dest
rm -f file                  # NOT: rm file

# For recursive operations
rm -rf directory            # NOT: rm -r directory
cp -rf source dest          # NOT: cp -r source dest
```

**Other commands that may prompt:**
- `scp` - use `-o BatchMode=yes` for non-interactive
- `ssh` - use `-o BatchMode=yes` to fail instead of prompting
- `apt-get` - use `-y` flag
- `brew` - use `HOMEBREW_NO_AUTO_UPDATE=1` env var

## Session Completion

Use the installed session-close skill and `ccore session-close` in the active
delivery session after required verification and review. The CLI owns integration,
synchronization, memory and cleanup for the exact supplied
resources. Do not run a parallel manual completion recipe. Resume a typed
retryable stop using its Session Close ID; publication awaiting human review
is not terminal completion. Report the CLI result and any project-specific
postconditions. Preserve existing authorization for the same concrete scope.
