# Project brief preferences

An existing `~/.claude/daily-brief.yml` may provide preferences. This is input to
the workflow, not a requirement to create a file or run an old orchestrator. Do
not bootstrap a historical four-project configuration.

```yaml
projects:
  - name: open-brain
    repo: cognovis/open-brain
    slug: open-brain
    issues: true
    docs_dir: docs
defaults:
  since: yesterday
  format: markdown
  detailed: false
  language: de
  timezone: Europe/Berlin
```

| Field | Meaning |
|---|---|
| `projects[].name` | Display name and request lookup key |
| `projects[].repo` | Registered key, resolved by `ccore repo resolve` |
| `projects[].path` | Legacy local path; resolve through the registry before use |
| `projects[].slug` | Open Brain project and brief reference; defaults to name |
| `projects[].issues` | Read hosted issues; defaults to true |
| `projects[].docs_dir` | Relative docs path for an explicitly requested docs scan |
| `defaults.since` | `yesterday`, `today`, `Nd`, or ISO date; request overrides it |
| `defaults.format` | Markdown |
| `defaults.detailed` | About 300 instead of 150 words per project |
| `defaults.language` | German by default; honor an explicit requested language |
| `defaults.timezone` | IANA timezone for date windows |

For `all`, select only configured projects. Without configuration, use one
requested repository or the current one; resolve an ambiguous `all` with the user.
Typed registry failures such as `repo_unknown` or `repo_path_unresolved` become
source warnings.

Daily records use `daily-brief-<slug>-<YYYY-MM-DD>` as `session_ref`; rollups use
`daily-brief-<slug>-<START>..<END>`. Both carry `do_not_compact: true` and
`schema_version: "1.5"`. Existing disk briefs may be read when requested, but no
automatic migration, deletion or export happens during ordinary generation.
