# Manual Session Learning Analysis

`ob learnings analyze` separates durable learnings from concrete work before any
clustering or promotion decision. It is intended for interactive review of
session-close backlogs, normally in cursor-addressed batches of 25 to 50 summaries.
Each invocation creates a durable analysis-run record before the long LLM work
starts, so a transport disconnect cannot discard a completed report.

## Why the Classification Happens First

A session summary mixes several different kinds of information:

- what happened in one session;
- unfinished repository or operational work;
- context-specific decisions;
- durable cause-and-effect knowledge;
- rules that already exist in standards or skills;
- generic or unsupported synthesis.

Treating all of those as learnings produces a noisy review queue and encourages
repository maintenance work to masquerade as durable knowledge. The command
therefore assigns every extracted claim to one of seven routes before it
clusters anything.

| Kind | Meaning | Next step |
|---|---|---|
| `learning` | Evidence-backed, generalizable cause/effect claim that changes future behavior | Cluster and apply the review gate |
| `todo` | Concrete unfinished change to a repository, deployment, configuration, or operation | Keep in the work-item queue |
| `decision` | Context-specific choice and rationale | Review as a decision, not a universal rule |
| `standard_candidate` | Evidence-backed rule that may deserve normative enforcement | Review separately before editing a standard |
| `skill_candidate` | Evidence-backed reusable procedure with judgment or branching | Review separately before editing a skill |
| `duplicate_doctrine` | Rule explicitly tied to an existing standard or skill artifact | Count as confirmation; do not create duplicate knowledge |
| `noise` | Status narration, generic advice, incomplete causal claims, or unsupported synthesis | Discard from knowledge review |

## Deterministic Gates

A claim remains a `learning` only when it includes all of the following:

- an observed behavior or outcome;
- a cause or mechanism;
- a future behavior change;
- concrete source evidence;
- a generalizability signal.

Imperative concrete changes such as "fix", "update", "add", "implement",
"ensure", or "configure" route to `todo` only when a verbatim source excerpt
also states that the work remains unfinished. The action and target are not
enough: a model-generated imperative is not source evidence. A descriptive
statement about completed work does not become a TODO merely because the model
emitted an action field. Standard and skill candidates must also satisfy the
causal evidence contract. A `duplicate_doctrine` candidate must name the
existing artifact it duplicates.

Candidates are atomic: their statement, observation, cause, future behavior,
and evidence must describe one mechanism. Fields from adjacent bullets or
independent findings must not be combined. A key decision remains a decision,
but its heading does not suppress a separate evidence-backed causal finding in
the same summary.

Explicit unresolved markers are checked in verbatim evidence as well as in the
candidate fields. Evidence may be a direct imperative or a source statement
such as "must still", "not yet", "still pending", or "has not been". A
historical gap such as "was missed" is not sufficient when the summary records
the subsequent fix. A normative "must" or "should" that states future behavior
is also not evidence of unfinished work unless it is part of an explicit pending
marker such as "must still" or "should be filed". Recovered work uses the
matching candidate field as its action and the source project as a fallback
target. An observation marked as a key decision is routed to decisions only when
the candidate is
non-generalizable. As a deterministic backstop, a TODO whose observation or
evidence explicitly says the work was added, implemented, fixed, merged,
deployed, or otherwise completed is removed from the work queue unless stronger
pending evidence identifies unfinished work. Completed candidates and
unsupported TODO labels with a full causal contract return to learning review;
incomplete ones route to noise.

In multi-summary batches, learning, standard, and skill candidates require
evidence. A TODO additionally requires evidence to survive deterministic
routing; decisions may omit it. Whenever evidence is present, every item must
be a verbatim excerpt of the title, content, or
narrative of the specific source summary named by `source_memory_id`, and at
least one excerpt must be unique within the input batch. Candidates with
missing required evidence, shared boilerplate only, paraphrased evidence, or
cross-summary evidence are rejected before routing, preventing adjacent session
summaries from borrowing each other's learnings. Invalid optional evidence on a
TODO or decision is stripped. A TODO with stripped or absent pending evidence
then routes to learning or noise rather than entering the work queue. Identical
summaries or candidates supported only by shared boilerplate remain held out
intentionally; this favors precision over recall during manual review.

Summaries that explicitly advertise causal material through headings such as
"Key learning", "Key findings", "Challenges encountered", "Surprising
findings", or "Root cause" receive a dedicated extraction call. Routine status
summaries remain grouped in bounded batches. This prevents a learning-rich
session from being omitted because it competed with unrelated summaries in the
same model context. The focused prompt explicitly treats a completed recovery as
possible evidence of a durable failure mechanism, including divergence between
tracker state and the actual external result. If a focused call still returns no
deterministically valid learning, the command retries that summary exactly once
with an explicit coverage reminder. Decisions and other distinct first-pass
claims are preserved, while duplicate atomic statements are reconciled in favor
of a validated learning and receive stable source-derived candidate IDs. The
retry is bounded and remains part of the manual, read-only analysis. If both
model passes still miss an explicit conditional bullet that contains its own
`Recovery:` safeguard, a conservative parser recovers that one causal contract
directly from the quoted source text. It does not synthesize generic lessons from
ordinary status bullets or from adjacent summary fields.

Only validated `learning` candidates enter semantic clustering. A cluster is
review-eligible only when it has support from at least two distinct source
session summaries. Severity alone never promotes a singleton. Held singletons
retain their severity and evidence so later runs can match genuine recurrence.

Clustering uses three proposal sources and two independent precision gates. The
first LLM pass proposes possible equivalent groups, while a batch embedding of
the causal learning fields independently shortlists semantically close pairs. A
bounded TF-IDF lexical pass adds cross-session pairs that share at least three
rare causal terms, covering false splits that fall below the embedding cutoff or
are omitted from a large first-pass proposal. The lexical pass excludes
same-session pairs and is capped at the same reconciliation budget as the other
sources. None of the proposal sources can merge candidates. The configured LLM
must first explicitly confirm each proposed pair has the same causal mechanism
and compatible future behavior. An independent adversarial verification pass
then audits only those tentative confirmations and defaults to rejection when it
finds a material difference in the evidenced causal mechanism or governing
failure invariant. Different phase-specific safeguards remain compatible when
they directly mitigate that same failure state and do not contradict or weaken
one another. Both passes must confirm the same canonical pair ID before a merge
is possible. Pairs that only share a topic, component,
vocabulary, or evidence remain separate. A method shared incidentally remains
separate, but it may be confirmed when the method itself is the evidenced causal
mechanism and both sessions derive the same durable future behavior. Claims may
also express one governing invariant through compatible operational consequences
at different workflow phases. Those pairs remain eligible only when they
identify the same evidenced failure mode or causal mechanism and neither
consequence weakens or contradicts the other. Shared workflow vocabulary and
merely non-contradictory actions are insufficient.
One narrow evidence-backed invariant is also recognized deterministically for
review: tracker or bead closure coexisting with Git work that is explicitly
unmerged, absent from main, or otherwise not landed. Both independent session
claims must state both sides of that divergence. A successful verification,
ordinary closed-bead status, or generic Git vocabulary cannot satisfy this rule.
The result is still only a review cluster and is never persisted automatically.
Confirmed pairs only combine
larger groups when every
cross-group cluster pair was also confirmed, preventing a broad middle claim
from transitively joining incompatible rules. The shortlist is bounded, and a
fair bounded budget reserves capacity for proposal-only pairs that fall below
the embedding threshold. When that proposal budget is saturated, sub-threshold
pairs are selected before proposal pairs already covered by semantic proximity.
Pair identities and member order are canonical, so
first-pass response ordering cannot duplicate adjudication work. A failed
reconciliation or verification preserves the conservative singleton partition. An incomplete
embedding response is logged and also falls back to singletons instead of
silently disabling reconciliation. Failure in any LLM pass also fails closed to
singletons. Runs with zero or one learning candidate skip clustering calls.
Review clusters include every member's causal fields and source evidence so a
human can audit equivalence without reopening each session summary.

## Usage

Analyze the newest 50 summaries and wait for the durable run to finish:

```bash
ob learnings analyze
```

The initial MCP call returns a run ID quickly. The CLI then polls short retrieval
calls until the run reaches `completed` or `failed`. Use `--detach` to return the
run ID immediately, or retrieve any run later:

```bash
ob learnings analyze --limit 50 --detach
ob learnings show 3ea86d12-a68f-4138-b6e7-1a75ca527f15
```

If the CLI loses its connection, the error includes the client-generated run ID.
Re-running with `--run-id <uuid>` is idempotent and does not start duplicate work.
After a server restart, repeat the original command with that run ID to resume a
run that still reports `running`. Detached execution is available only through
the MCP transport; direct mode stays attached to the local process.

The installed CLI uses the authenticated Open Brain MCP endpoint by default, so
database and LLM credentials remain on the server. The caller needs the
`evolution` scope because the command sends a bounded batch of stored summaries
to the configured server-side LLM.

Filter the read by project and writer source:

```bash
ob learnings analyze \
  --limit 50 \
  --project open-brain \
  --source session-close
```

Every completed report includes an opaque `next_cursor`. Pass it to the next
window; the cursor is exclusive and internally binds both `created_at` and memory
ID, so tied timestamps cannot duplicate or skip summaries:

```bash
ob learnings analyze --limit 50 --cursor '<next_cursor>'
```

Machine-readable output uses the global JSON flag:

```bash
ob --json learnings analyze
```

The command uses the configured Open Brain LLM provider. Session summaries are
treated as untrusted evidence in both extraction and clustering prompts. An
optional `--model` value overrides the configured model for one manual run; it
names the analysis LLM only and is unrelated to the session execution context
below.

## Session Execution Context

Every learning cluster (reviewable, reviewed and held) carries an
`execution_context` object counting the session summaries behind it by the
model and harness that ran each session:

```json
"execution_context": {
  "by_model": {"claude-opus-5-5": 2, "unknown": 1},
  "by_harness": {"claude-code": 1, "unknown": 2}
}
```

The counts come from each source summary's `metadata.execution_context`, an
optional object `{"model_id": "<id>", "harness": "<name>"}` whose keys a writer
omits when it does not know them (`docs/standards/provenance-schema.md`). It is
caller-reported, operational metadata: it is not part of
`metadata.provenance.origin`, `compute_origin_attestation_digest` does not read
it, and it grants no epistemic label or promotion authority. A summary without
the key, such as
every summary written before it existed, counts as `"unknown"`. The terminal
output shows the same counts as `Session execution context: models ...;
harnesses ...`. A learning seen under one model only may be a model-specific
workaround rather than a cross-model invariant. The distribution is
caller-reported and advisory: it gates neither clustering nor review
eligibility. The values come from the same read-only summary query and never
enter the extraction or clustering prompts.

Operators with a local `DATABASE_URL` can explicitly bypass MCP transport:

```bash
ob learnings analyze --direct
```

`OB_DIRECT=1` provides the same explicit opt-in. Direct mode is not the default.
Direct mode also persists the run ledger and therefore applies the normal
idempotent schema migrations before analysis.

## Durable Run Ledger

`session_learning_analysis_runs` is operational provenance, not curated memory.
It stores the run UUID, terminal status, exact parameters, source memory IDs,
next cursor, completed report, bounded failure context, and timestamps. The report
retains each cluster's source summary IDs. A read-only lexical lookup also surfaces
up to three existing `learning` memories with shared terms; it bypasses public
search methods so it does not increment access counters or trigger recall decay.

Only the run ledger is written automatically. It never becomes a second review
ledger: `accept`, `covered_obsolete`, `project_only`, and `dismiss` remain explicit
`ob learnings review` operations.

## Manual Review Ledger

Each learning cluster includes a stable review key derived from the exact sorted
set of supporting memory IDs. Transient `L###` display IDs and source ordering do
not affect this key. Adding or removing a supporting source produces a new key so
the changed cluster returns to active review.

Record a decision only after inspecting the cluster, its member claims, and its
evidence:

```bash
ob learnings review session-learning:v1:21617,26870 \
  --decision covered_obsolete \
  --reason "Receipt-bound ship now precedes finalize." \
  --canonical-learning "Closed tracker state did not prove landed code."
```

The four decisions are classifications:

- `accept`: the learning is valid for later explicit handling;
- `covered_obsolete`: a newer enforced workflow covers the former failure mode;
- `project_only`: the claim is useful only in its project context;
- `dismiss`: the claim should not continue through learning review.

None of these decisions creates a memory, promotes a standard or skill, changes
priority, or invokes materialization. The command appends an audit row containing
the decision, reason, canonical-learning snapshot, source IDs, timestamp, and the
authenticated OAuth reviewer. API-key and URL-token requests have no human OAuth
identity and are rejected for this write. Later analysis uses the latest row for
the key and moves the cluster from `reviewable_learning_clusters` to
`reviewed_learning_clusters` only when the canonical-learning snapshot is unchanged
or differs by bounded lexical paraphrasing. Changes in explicit or contracted
negation, paired `un`/`non`/`dis` prefix polarity, comparison operators, incompatible
quantity-token sets (including units and version-like tokens), short ambiguous text,
and low-overlap rewrites continue to fail open. A shorter paraphrase may omit
quantities when its remaining quantity tokens are a subset of the approved snapshot;
the production case deliberately permits `42%` to stand in for `10/24, 42%`.
Accepted wording variation is explicit: `review_canonical_paraphrased=true`
accompanies the reviewed cluster, and the terminal renderer shows both the current
wording and the approved snapshot.

The v1 key deliberately treats the complete source set as the review identity. If
one run produces more than one reviewable cluster with the same source set, those
clusters are ambiguous. They remain active with `review_identity_conflict=true`
even if a prior decision exists. This fail-open behavior prevents a visible
identity collision from silently hiding a different claim.
When a prior row exists for the ambiguous key, the report retains it as
`conflicting_review` for re-adjudication context.

LLM wording can change across runs without changing the learning. A conservative
lexical comparison accepts high-overlap paraphrases while requiring compatible
guarded polarity, comparison, and quantity evidence. If the current canonical
learning changes materially or the comparison is ambiguous, the cluster remains active with
`review_canonical_drift=true` and exposes the prior row as `stale_review`.

## Possible Recurrence After `covered_obsolete`

`covered_obsolete` claims that a newer enforced mechanism fixed a failure mode.
When that failure recurs, the new source summary changes the exact review key, so
the cluster returns to active review without its prior decision. A recurrence in a
later, disjoint summary window shares no source IDs with the earlier review and
may appear only as a held singleton.

Every reviewable cluster and every held cluster therefore carries a read-only
`prior_covered_obsolete` list. Analysis reads the latest row per review key and
keeps only keys whose latest decision is `covered_obsolete`; a key later
reclassified as `accept`, `dismiss` or `project_only` emits no hint. A prior row
matches in one of two ways:

- `source_overlap`: a supporting source memory ID of the cluster appears in the
  prior row's `source_memory_ids`;
- `lexical_snapshot`: no source overlap, but the cluster's canonical learning
  matches the prior row's `canonical_learning` snapshot under the same
  conservative paraphrase comparison that keeps reviewed clusters reviewed
  (guarded polarity, comparison and quantity tokens).

Source overlaps come first, then lexical matches, each newest decision first, at
most three per cluster. A cluster that stays active although its own key has a
`covered_obsolete` row (canonical drift or an identity conflict) lists that row as
a `source_overlap` hint too.

```json
"prior_covered_obsolete": [
  {
    "review_key": "session-learning:v1:21617,26870",
    "reason": "Receipt-bound ship now precedes finalize (cognovis/library#12).",
    "canonical_learning": "Closed tracker state did not prove landed code.",
    "created_at": "2026-07-15T12:00:00+00:00",
    "match_kind": "source_overlap",
    "timing_signal": "postdates_decision"
  }
]
```

`timing_signal` is `postdates_decision` when the newest source summary behind the
cluster was created strictly after the review row, and
`predates_decision_check_fix_date` otherwise. A backward cursor walk reaches
summaries older than the decision; those describe the failure before its fix, not
a recurrence after it.

The hint is advisory. The cluster stays in its queue, nothing is suppressed, and
no review row, memory, access counter or priority changes; no outcome is
recorded automatically. The lookup runs in a repeatable-read, read-only
transaction. When the caller allows a missing review ledger
(`allow_missing_review_ledger=True`), a missing `session_learning_reviews` table
yields no hints, as it yields no reviews. The terminal output shows each
hint as `Possible recurrence after covered_obsolete (advisory; verify against the
fix date on the retro issue): <review_key> [<match_kind>, <timing_signal>]`,
followed by the fixed learning snapshot, its decision time and its reason.

Name the fix's tracker reference in the `--reason` of every `covered_obsolete`
review, such as `--reason "Receipt-bound ship now precedes finalize
(cognovis/library#12)."`. The hint repeats that reason, so a reviewer can check the
fix date on the hosted `retro` issue, where outcome adjudication stays.

## Source-Memory Boundary

The session-summary and existing-learning queries run in read-only,
repeatable-read transactions. The command does not use public retrieval search,
so it does not increment access counts or apply recall-triggered priority changes.
Apart from its dedicated analysis-run ledger, it does not:

- change memory or lifecycle status;
- change priority;
- save extracted memories;
- create work items;
- edit standards or skills;
- activate a scheduler.

Reading review-ledger rows does not change this boundary. The separate
`learnings review` command writes only the review ledger. Analysis-run records do
not classify or mutate any source memory.

The operator reviews the separated queues and decides what, if anything, should
be persisted or promoted in a later explicit workflow.
