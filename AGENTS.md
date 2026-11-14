# Agent Instructions

## Tool usage content

This repository owns the `ob-cli`, `people-query` and `daily-brief` skills and
the `open-brain-http-client` standard. Read [Library content](docs/library-content.md)
for the source catalog, provenance and install/sync route. Authored sources live
under `skills/` and `standards/`. The repository keeps no installed copy of a
Library skill, agent or standard: those come from the `cognovis` plugin, named
`/cognovis:<skill>` and `cognovis:<agent>` where the bare name does not resolve.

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

## Releasing

cognovis-release releases the `open-brain` Python package after a pull request
lands (cognovis/cognovis-platform#208). `ccore pr merge` calls
`cognovis-release landed` on the operator host for the landed commit, and every
landed commit that touches the package's paths is released and published in
that run. Do not prepare a release commit, bump a version, edit `CHANGELOG.md`
for a release, or push a release tag by hand.

- `.cognovis/repo.toml` declares the package: product `open-brain`,
  distribution `open-brain`, paths `python/` except `python/tests/`,
  `python/scripts/` and `python/uv.lock`, no tag prefix. Its `[landing]`
  section makes `ccore pr merge` wait for CI, because the release runs no gate
  of its own.
- Versions are CalVer, `YYYY.M.MICRO` (first `2026.10.0`), tagged
  `vYYYY.MM.MICRO` with the month zero-padded in the tag only. cognovis-release
  assigns the version and tags the released commit; the SemVer tags up to
  `v0.34.0` are history and do not continue.
- cognovis-release runs `scripts/release/package.py` (script contract
  version 1) from the repository root: `build` stamps the version into
  `python/pyproject.toml` and builds the one wheel, `publish` uploads it to the
  Forgejo package index. The version committed in `python/pyproject.toml` is
  not the released version.
- The release notes are the texts of the pull requests that landed since the
  previous release; write the pull request description for that reader.
- Manual catch-up, for a landed commit that was not released, on the operator
  host: `cognovis-release open-brain`.
- No workflow publishes the package. The former tag-triggered
  `.forgejo/workflows/release.yml` and its `cliff.toml` are removed; the first
  transport release was 2026.10.0.

## Session Completion

Use the installed session-close skill and `ccore session-close` in the active
delivery session after required verification and review. The CLI owns integration,
synchronization, memory and cleanup for the exact supplied
resources. Do not run a parallel manual completion recipe. Resume a typed
retryable stop using its Session Close ID; publication awaiting human review
is not terminal completion. Report the CLI result and any project-specific
postconditions. Preserve existing authorization for the same concrete scope.
