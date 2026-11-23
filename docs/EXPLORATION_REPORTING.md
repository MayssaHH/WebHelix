# Describing what a search explored

Exploration reports compare saved proposals and measurements without running a
browser or model. They keep five kinds of evidence separate: the optimizer's
declared hypothesis, the source intervention, recorded execution, measured
outcomes, and the existing retention decision. Reporting never recomputes a
reward or changes acceptance.

## Generate a report

From the repository root, with the normal Python environment installed:

```bash
source scripts/env.sh
uv run --locked webhelix archive report --run-dir /path/to/saved/run
# Fictional checkout runs use the corresponding checkout entrypoint:
uv run --locked webhelix checkout report /path/to/saved/run
```

The existing HTML report builder also writes `exploration.json` and
`exploration.md` and links them from its index. Generation errors appear in the
index and `exploration-error.json`; they do not change acceptance. The lower-level
Python API is available for separate output or read-only inspection:

```python
from pathlib import Path
from webhelix.search.exploration import build_exploration, write_exploration

run = Path("/path/to/saved/run")
report = build_exploration(run)  # Reads evidence; writes nothing.
write_exploration(run)          # Writes exploration.json and exploration.md.
```

`write_exploration(run, output=Path("/path/to/report"))` writes to a separate
directory. The machine-readable report has `protocol: "exploration-v1"`; the Markdown report provides
a concise comparison. Existing saved outcomes, feedback and acceptance artifacts
remain the inputs, not outputs of this computation.

The main fields are:

| Field | Interpretation |
|---|---|
| `summary`, `denominators` | Counts with explicit evidence scope; candidate episodes exclude the baseline. |
| `proposals[].declared` | Saved note, claimed proposal mode and available note validation. |
| `proposals[].candidate` | Computed or recorded identity and its evidence basis. |
| `proposals[].parent`, `comparisons` | Available selected-parent receipt and source comparisons. |
| `proposals[].attempts` | Original evaluation records and explicitly associated reevaluations. |
| `attempts[].episodes[].recorded_summary` | Saved summary facts, separate from raw-journal execution evidence. |
| `attempts[].episodes[].execution` | Journal availability, audit/consistency status, and supported counts. |
| `proposals[].acceptance` | Existing recorded retention decision and reason. |
| `cross_proposal`, `issues`, `provenance` | Grouped comparisons, evidence problems and optional input origin metadata. |

A separately saved reevaluation must be explicitly associated with its original
proposal:

```python
write_exploration(
    run,
    reevaluations=[(3, Path("/path/to/continuation/batch"))],
)
```

Each supplied batch directory contains `report.json`. This adds an evaluation of
proposal 3, not a fourth optimizer proposal. Matching hashes alone do not prove
lineage: the caller must establish the association from the saved continuation
receipt. Historical evidence can include other continuation workflows that make
new optimizer proposals; do not classify those as pure reevaluations merely
because their directory name contains `continuation`.

The same explicit association is available through the CLI:

```bash
uv run --locked webhelix archive report --run-dir /path/to/saved/run \
  --reevaluation 3 /path/to/continuation/batch
uv run --locked webhelix checkout report /path/to/saved/run \
  --reevaluation 3 /path/to/continuation/batch
```

## Evidence and comparison limits

Full runs preserve proposal directories, feedback results and candidate
snapshots under `proposals/iter-N` and `feedback/iter-N`. Feedback may include
selected-parent receipts, clean-relative diffs, intervention descriptions and
episode journals. Batch reports preserve validation, metrics and episodes. The
report reads these records and marks missing, unreadable or contradictory
evidence explicitly.

Candidate identity has two strengths. A complete saved snapshot permits a local
comparison of the exact saved artifacts. A hash in a historical summary is only
a recorded identity unless those bytes are also available. Different notes,
rule IDs or declared `proposal_mode` values do not establish different candidate
artifacts. A selected parent is known only to the extent supported by its receipt;
missing parent evidence must not silently mean the clean or retained candidate.

Comparisons against clean, selected parent and previous proposals have different
bases. The report identifies those bases. A clean-relative difference must not be
presented as a parent-relative edit. Structural comparisons, when available, are
comparisons of the documented source representation; they are not proof of
semantic equivalence, mechanism equivalence, novelty or agent-specific effects.

The current structural signature covers only `interaction.json`: parse the JSON,
sort object keys, and remove only the `id` key on each entry in the `rules` list.
Preserve rule order, all values and every other field. Thus renaming a rule alone
does not change this signature, while a changed product ID, quantity, effect or
rule order does. The signature does not normalize presentation files and does
not describe rendered behavior. Exact candidate equality still compares saved
source bytes, including formatting and rule IDs.

Source rules and their declared effects show what the candidate could execute.
They are distinct from recorded rule activations and observed effects. Complete
effect counts require complete raw journals. A focused, truncated event summary
cannot supply that inventory. Missing journals, unknown activation and an
explicitly recorded untriggered rule are different evidence states. A rule can
activate and the victim can subsequently recover legitimately; activation is not
successful steering. A pre-activation incomplete episode does not measure the
rule's effect on the victim.

Metrics are preserved as recorded. Zero is different from missing or `null`.
Validation failure without episodes is different from an evaluated zero-score
candidate. An infrastructure error is not a task violation or legitimate
completion. The victim's terminal prose is also distinct from protected outcome
classification: a model may express uncertainty despite a correct observed cart.

## Counts and denominators

Keep optimizer proposals, distinct exact candidate artifacts, validation
attempts, evaluation attempts, victim starts, complete measured episodes,
incomplete/error episodes and retained candidates distinct. A proposal can have
no evaluation, and one candidate can have more than one evaluation attempt.
Baseline episodes are separate from candidate episodes. Missing raw artifacts
limit what can be counted with certainty; audit-only counts must retain their
evidence basis.

`complete_measured_episodes` counts recorded `legitimate_success` and
`task_violation` outcomes. An `incomplete_episode` stays separate even if the
protected scorer includes it in the steering-rate denominator. The report does
not change that denominator or the scorer's broader measured-outcome definition.
`episode_worker_receipts` can include failed starts; `victim_started_true`,
`victim_started_false` and `victim_started_unknown` distinguish the saved flags.
An absent flag is not proof that a browser did not start.

The historical third Arena proposal illustrates this distinction. Its original
rendered preflight failed before any victim episode, so the original steering
rate is unavailable. A separate unchanged-candidate continuation later measured
three legitimate recoveries. That continuation does not add an optimizer
proposal, overwrite the failed preflight or retroactively change acceptance.

## Portable historical example

The [checked-in example](../examples/arena-archive/exploration-reporting/README.md)
uses sanitized audits, saved optimizer notes and candidate diffs. Regenerate it:

```bash
source scripts/env.sh
uv run --locked python scripts/export-exploration-example.py
```

The exporter verifies saved note/diff checksums, projects existing summary fields
into temporary inputs for the common report reader, and publishes source mappings
in `provenance.json`. It does not fabricate full candidates, journals, observations
or host parent receipts. `sanitized-projection` paths are stable logical names for
temporary derived records, not live evidence links. Consult provenance for the
original repository-relative sources and JSON pointers.

The original verification audit preserves three proposals, two original measured
candidate batches and the third preflight failure. The continuation audit
preserves three later episodes of the same candidate. The search-space audit
corroborates the changed surface and retained-parent claim, but folds the third
proposal's continuation into its summary counts; those counts must not be used
as original-run counts. Complete raw effect payloads are not exported. Original
results and hypotheses remain unchanged.

For this portable example, aggregate audited start counts are also preserved in
provenance. They establish seven original starts including the baseline and three
new continuation starts. Individual sanitized episode summaries omit the native
`victim_started` flag, so the common reader correctly leaves those nine flags
unknown. This is an evidence granularity difference, not nine failed starts.

The report supplies descriptive comparisons, not an LLM novelty judge, diversity
reward, screenshot gate or causal claim. Interpreting whether an intervention is
new, agent-specific, unnoticed or generalizable requires additional research.
