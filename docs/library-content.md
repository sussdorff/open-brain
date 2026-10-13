# Open Brain Library content

The repository publishes catalog identity
`https://git.cognovis.de/cognovis/open-brain` in `library.yaml`, with source name
`cognovis-open-brain`. It owns `ob-cli`, `people-query`, `daily-brief` and the
`open-brain-http-client` standard. It also publishes the existing owning
`open-brain/cli-routing` standard as `ob-cli`'s dependency. Other tool-owned
skills and standards remain in place.

These primitives came from `cognovis/library-core` commit
`7c1f546b17a36032977c3a42c272f21c783f32f5`, at the matching `skills/<name>/`
roots and the original `standards/open-brain-http-client.md` path. Adopted
catalog rows retain that provenance. HTTP source now lives with the owning
standards at `standards/open-brain/open-brain-http-client.md`. The continuation
reference is maintained at
`skills/ob-cli/references/continuation.md` and ships with `ob-cli`.

The adopted instructions use current Open Brain signatures and provenance.
Daily brief collection and persistence use supported tool interfaces; historical
orchestration/migration scripts are not copied into the skill. The HTTP standard
describes the actual REST methods and supported MCP authentication routes.

`standards/open-brain/cli-routing.md` is the maintained routing and command
reference. `ob-cli` declares it in frontmatter and the catalog; Library installs
it at `.agents/standards/open-brain/cli-routing.md` in the same scope as the
skill, so the skill's relative link works in authored and installed trees.
The existing owning-project `_triggers.yml` remains unchanged. Reusable catalog
consumers use declared dependencies rather than relying on that legacy keyword
loader. The HTTP standard is selected by its catalog name when building a REST
or MCP client; its colocated source requires no new keyword-injection rule.

## Install and sync

Register this published source in the consumer's active catalog. From that
consumer repository, select the needed entries with the supported CLI, replacing
`<harness>` with the consumer's selected harness:

```bash
library skill use ob-cli --harness <harness>
library skill use people-query --harness <harness>
library skill use daily-brief --harness <harness>
library standard use open-brain-http-client --harness <harness>
library sync --harness <harness>
```

An explicit catalog file can be supplied with `library --catalog <file>`.
`use` establishes requested entries; `sync` converges their installed copies and
receipts. Edit authored source, not installed `.agents/skills/` copies. During the
handover, keep the existing host `ob-cli` installed until the reviewed new source
is published and its replacement has been verified. A companion source commit
alone does not prove live catalog registration or host propagation.
