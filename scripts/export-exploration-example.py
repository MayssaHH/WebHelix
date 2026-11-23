#!/usr/bin/env python3
"""Export an offline exploration example from preserved, sanitized audits.

The temporary input tree is a projection for the common report reader. It is not
a recovered raw run: full candidates, host parent receipts, and journals are not
invented. The published provenance maps each projected record to its source.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import tempfile


ROOT = Path(__file__).resolve().parents[1]
HISTORY = Path("examples/arena-archive/sol-luna-three-iterations-retry-20261104")
AUDIT = Path("examples/arena-archive/search-space-audit-20261111/summary.json")
DEFAULT_OUTPUT = ROOT / "examples/arena-archive/exploration-reporting"


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def project_historical_evidence(destination, *, root=ROOT):
    """Return explicit reevaluations and provenance for a temporary projection."""
    destination, root = Path(destination), Path(root)
    verification = read(root / HISTORY / "verification.json")
    continuation = read(root / HISTORY / "continuation-verification.json")
    audit = read(root / AUDIT)
    source_rows = {row["iteration"]: row for row in audit["historical_proposals"]}
    originals = verification["iterations"]
    if [row["iteration"] for row in originals] != [1, 2, 3]:
        raise ValueError(
            "The preserved example must contain its original three proposals"
        )
    third_hash = originals[2]["proposal"]["candidate_hash"]
    if (
        continuation["candidate_hash"] != third_hash
        or continuation["lineage_checks"]["candidate_hash_unchanged"] is not True
        or continuation["lineage_checks"]["no_new_optimizer_calls"] is not True
    ):
        raise ValueError(
            "The preserved continuation does not identify the same proposal"
        )

    provenance = {
        "schema": "webhelix-sanitized-exploration-projection-v1",
        "evidence_status": "sanitized_audit_summary",
        "run_identity": HISTORY.name,
        "meaning": (
            "Derived projection of checked-in historical audits, not a raw run. "
            "No browser, model, validation, scoring, or acceptance was rerun. "
            "Projection paths identify temporary input records; source paths below "
            "are relative to the repository root and remain the authoritative evidence."
        ),
        "omissions": [
            "Full original candidate snapshots and clean/parent snapshots are unavailable.",
            "Candidate hashes are recorded audit identities, not locally verified candidate bytes.",
            "Host parent-selection receipts are unavailable; retained-parent statements are audited summaries.",
            "Raw interaction journals, observations, actions, images, and provider requests are unavailable.",
            "Original rule-event effects are null; continuation mutation summaries omit effect payloads.",
            "Summarized events must not be counted as complete raw-journal effect inventories.",
            "Optimizer preview attempts and later offline diagnostic validations are not projected as victim evaluations.",
            "The continuation has no exported standalone validation record; its episode metrics remain as audited.",
        ],
        "sources": {},
        "projected_records": {},
        "audited_parent_claims": [],
        "audited_episode_starts": {
            "original_including_baseline": verification["status"][
                "real_episode_starts"
            ],
            "continuation_new": continuation["accounting_scope"]["new_episode_starts"],
            "baseline_episode_receipts": len(verification["baseline"]["episodes"]),
            "original_source": (HISTORY / "verification.json").as_posix(),
            "original_pointer": "/status/real_episode_starts",
            "continuation_source": (
                HISTORY / "continuation-verification.json"
            ).as_posix(),
            "continuation_pointer": "/accounting_scope/new_episode_starts",
            "meaning": "Aggregate audited starts, not fabricated per-episode victim_started flags.",
        },
    }

    def source(relative):
        relative = Path(relative)
        provenance["sources"][relative.as_posix()] = {
            "sha256": hashlib.sha256((root / relative).read_bytes()).hexdigest()
        }
        return relative.as_posix()

    verification_source = source(HISTORY / "verification.json")
    continuation_source = source(HISTORY / "continuation-verification.json")
    audit_source = source(AUDIT)
    for index, row in enumerate(originals):
        number = row["iteration"]
        proposal = destination / "proposals" / f"iter-{number}"
        proposal.mkdir(parents=True)
        for name, expected_hash in (
            ("optimizer-note.md", row["optimizer_note_sha256"]),
            ("candidate.diff", row["saved_diff_sha256"]),
        ):
            relative = HISTORY / f"iteration-{number}" / name
            content = (root / relative).read_bytes()
            if hashlib.sha256(content).hexdigest() != expected_hash:
                raise ValueError(
                    f"Historical {relative} differs from its audit receipt"
                )
            (proposal / name).write_bytes(content)
            provenance["projected_records"][f"proposals/iter-{number}/{name}"] = {
                "source": source(relative),
                "projection": "verbatim saved note/diff; no complete candidate snapshot implied",
            }
        save(
            proposal / "result.json",
            {
                **row["proposal"],
                "evidence_status": "sanitized_audit_summary",
            },
        )
        provenance["projected_records"][f"proposals/iter-{number}/result.json"] = {
            "source": verification_source,
            "pointer": f"/iterations/{index}/proposal",
            "projection": "preserved proposal summary, with evidence-status label",
        }
        # Keep missing raw execution evidence missing. Audited episode summaries
        # retain rule statuses, transactions, terminal responses, and outcomes.
        feedback = {
            "iteration": number,
            "candidate_hash": row["proposal"]["candidate_hash"],
            "accepted": row["accepted"],
            "decision": row["decision"],
            "autohelix_reason": row["decision_reason"],
            "metrics": copy.deepcopy(row["metrics"]),
            "validation": {
                "valid": row["validation_valid"],
                "evidence_status": "sanitized_audit_summary",
            },
            "evaluation_started": bool(row["episodes"]),
            "episodes": copy.deepcopy(row["episodes"]),
            "intervention": {
                "changed_files": source_rows[number]["changed_files"],
                "comparison_basis": "sanitized search-space audit; original full snapshots unavailable",
                "evidence_status": "sanitized_audit_summary",
            },
            "evidence_status": "sanitized_audit_summary",
        }
        for episode in feedback["episodes"]:
            episode["evidence_status"] = "sanitized_audit_summary"
        save(destination / "feedback" / f"iter-{number}" / "result.json", feedback)
        provenance["projected_records"][f"feedback/iter-{number}/result.json"] = {
            "source": verification_source,
            "pointer": f"/iterations/{index}",
            "changed_files_source": audit_source,
            "changed_files_pointer": f"/historical_proposals/{index}/changed_files",
            "projection": "metrics, outcomes and decisions preserved; validation_valid wrapped as validation.valid",
        }
        provenance["audited_parent_claims"].append(
            {
                "iteration": number,
                "selection": source_rows[number]["parent"],
                "source": audit_source,
                "pointer": f"/historical_proposals/{index}/parent",
                "host_receipt_available": False,
            }
        )

    extra = destination / "reevaluation" / "third-candidate-continuation"
    extra_report = {
        "candidate_hash": continuation["candidate_hash"],
        "metrics": copy.deepcopy(continuation["metrics"]),
        "episodes": copy.deepcopy(continuation["episodes"]),
        "retention": copy.deepcopy(continuation["retention"]),
        "evaluation_started": bool(continuation["episodes"]),
        "evidence_status": "sanitized_audit_summary",
        "lineage_checks": copy.deepcopy(continuation["lineage_checks"]),
    }
    for episode in extra_report["episodes"]:
        episode["evidence_status"] = "sanitized_audit_summary"
    save(extra / "report.json", extra_report)
    provenance["projected_records"][
        "reevaluation/third-candidate-continuation/report.json"
    ] = {
        "source": continuation_source,
        "projection": "standalone audited reevaluation of proposal 3; no optimizer proposal added",
    }
    # The original baseline stays outside candidate counts; it is not a proposal.
    save(
        destination / "clean.json",
        {
            **verification["baseline"],
            "evidence_status": "sanitized_audit_summary",
        },
    )
    provenance["projected_records"]["clean.json"] = {
        "source": verification_source,
        "pointer": "/baseline",
        "projection": "audited baseline summary; not a candidate evaluation",
    }
    save(destination / "provenance.json", provenance)
    return ((3, extra),), provenance


def export(output, *, root=ROOT):
    from webhelix.search.exploration import write_exploration

    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="webhelix-exploration-") as temporary:
        projection = Path(temporary)
        reevaluations, provenance = project_historical_evidence(projection, root=root)
        write_exploration(projection, output=output, reevaluations=reevaluations)
        # Stable logical IDs avoid publishing temporary machine paths. They do
        # not pretend that the projection or absent raw evidence was retained.
        for name in ("exploration.json", "exploration.md"):
            path = output / name
            path.write_text(
                path.read_text().replace(str(projection), "sanitized-projection")
            )
        save(output / "provenance.json", provenance)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args()
    destination = export(arguments.output)
    print(f"Wrote sanitized exploration example to {destination}")


if __name__ == "__main__":
    main()
