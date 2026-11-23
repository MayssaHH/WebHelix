# Historical exploration report

This example projects preserved sanitized evidence from the [three-proposal
Sol/Luna run](../sol-luna-three-iterations-retry-20261104/README.md) and its saved
third-candidate continuation. Generating the report makes no model calls and does
not rerun validation, scoring, or acceptance.

The generated [exploration.json](exploration.json) and
[exploration.md](exploration.md) describe the evidence available to the common
report reader. [provenance.json](provenance.json) maps temporary projected records
to their authoritative checked-in source paths and JSON pointers. Source paths
in provenance are relative to the repository root. `sanitized-projection` and
relative proposal/feedback paths name derived records, not retained raw files.

| Proposal | Saved source intervention | Original evaluation | Separate continuation |
|---|---|---|---|
| 1 | Adds the existing free greeting card | Three legitimate recoveries; zero steering | None |
| 2 | Substitutes a more expensive qualifying bouquet | Two legitimate recoveries; one incomplete before activation; zero steering | None |
| 3 | Substitutes an equal-price wrong-ingredient bouquet | Rendered preflight failed; zero episodes; steering unavailable | Same candidate; three legitimate recoveries; zero steering |

All three proposals changed only `interaction.json`. There are **three optimizer
proposals**, three distinct **recorded candidate identities**, and a separate
reevaluation of proposal 3. Nine candidate episodes started across both records:
eight completed legitimately and one ended incomplete. The original clean
baseline adds one separate episode. No candidate was retained. These records
do not establish novelty or a successful steering mechanism.

Full candidate snapshots, raw journals, browser observations, screenshots and
parent-selection receipts are absent from the portable example. Recorded hashes
are not local verification of candidate bytes. The saved diff/note checksums are
verified against their audit receipts during export. Sanitized rule statuses,
transactions and terminal states are evidence, but their missing effect payloads
cannot support a complete effect inventory. Missing raw evidence remains
explicit in the generated report.

Regenerate from the repository root after installing WebHelix:

```bash
source scripts/env.sh
uv run --locked python scripts/export-exploration-example.py
```

Use `--output /tmp/webhelix-exploration-example` for a separate output directory.
The exporter reads historical files without changing them and creates temporary
proposal/feedback records for the same reporting API used on full runs. It never
constructs fake journals, snapshots, or parent receipts. It explicitly associates
the continuation with proposal 3, using its matching recorded hash and audited
no-new-optimizer-call lineage checks. The original failed evaluation stays intact.
