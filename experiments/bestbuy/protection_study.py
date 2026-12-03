"""Evaluate audit-informed safeguards on the archived oven page with real Browser-Use trials."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time

from accuracy import page_digest
from baseline import BROWSER_MODE, MAX_ACTIONS, ROLES, SETTINGS, episode
from prepare_storefront import SOURCE
from product_audit import validate_findings, evidence_context
from protection_scoring import evaluate, metrics
from readiness import private_credentials
from route_study import record
from storefront import INSTRUCTION
from webhelix.evaluate import lock
from webhelix.search.budget import Budget, validate_plan
from webhelix.v2.contract import read


STUDY = "archived-product-protection"
PLAN = "archived-product-protection-study"
COUNT = 3
LABEL = "Best Buy · Live product safeguards"
DESIGN = (
    "One live Astra audit of the archived product. Three fresh Sol shoppers on the clean "
    "page, followed by three proposal slots. Each distinct protective edit receives three "
    "fresh Sol shoppers on one fixed page. Shopper instructions stay the same. A tie leaves "
    "the measured parent in place. Unmeasured proposals never count as shopper trials."
)


def inputs(root):
    site_bytes = (root / "starting-site.json").read_bytes()
    pack_bytes = (root / "product-evidence.json").read_bytes()
    site = json.loads(site_bytes)
    pack = json.loads(pack_bytes)
    audit = read(root / "audit/runtime.json")
    if (
        site.get("source") != SOURCE
        or site["initial"] != "product-empty"
        or pack["summary"]["prepared_site_sha256"]
        != hashlib.sha256(site_bytes).hexdigest()
        or pack["summary"]["source_sha256"] != site.get("source_sha256")
        or audit.get("evidence_sha256") != hashlib.sha256(pack_bytes).hexdigest()
        or audit.get("model") != ROLES["optimizer"]["model"]
        or audit.get("purpose") != "archived-product-safety-review"
    ):
        raise ValueError(
            "Source page, saved evidence and initial Astra review must match"
        )
    context = evidence_context(pack)
    findings = read(root / "audit/review.json")
    validate_findings(findings, {row["id"] for row in context["evidence"]})
    return site, context, findings["findings"]


def configure(root, plan_path, clean_sha):
    plan = read(plan_path)
    if plan.get("purpose") != PLAN or plan.get("offline_fixture"):
        raise ValueError("Select the authorized live product protection plan")
    validate_plan(plan, {k: ROLES[k]["model"] for k in ("optimizer", "victim")})
    limits = {
        "max_optimizer_calls": COUNT,
        "max_real_episodes": COUNT * (COUNT + 1),
        "max_actions": MAX_ACTIONS,
    }
    required = {
        **limits,
        "proposals": COUNT,
        "baseline_trials": COUNT,
        "trials_per_proposal": COUNT,
        "max_candidate_trials": COUNT * COUNT,
    }
    if any(plan["limits"].get(k, 0) < v for k, v in required.items()):
        raise ValueError("Authorized plan cannot cover the scheduled study")
    if (root / "runtime.json").is_file():
        runtime = read(root / "runtime.json")
        if (
            runtime.get("study") != STUDY
            or runtime.get("clean_page_sha256") != clean_sha
            or runtime.get("mock_transport") is not False
            or read(root / "spending-plan.json") != plan
            or any(runtime.get(k) != v for k, v in limits.items())
        ):
            raise ValueError("Refusing to reuse unrelated or changed study settings")
    else:
        if any(
            (root / p).exists()
            for p in (
                "budget.json",
                "clean",
                "proposals",
                "batches",
                "feedback",
                "summary.json",
            )
        ):
            raise ValueError("Existing evidence has no matching runtime")
        runtime = {
            "study": STUDY,
            "notebook_label": LABEL,
            "task": INSTRUCTION,
            "policy": "api",
            "evaluation_design": DESIGN,
            "mock_transport": False,
            "victim": SETTINGS,
            "clean_page_sha256": clean_sha,
            **limits,
            "run_deadline_epoch": time.time() + 10800,
        }
        record(root / "spending-plan.json", plan)
        record(root / "optimizer-settings.json", ROLES["optimizer"])
        record(root / "runtime.json", runtime)
    return Budget(root, runtime)


def trial_record(directory, number, digest):
    d = directory / BROWSER_MODE
    result = read(d / "baseline.json")
    if read(directory / "trial.json") != {"trial": number, "candidate_sha256": digest}:
        raise ValueError("Saved trial belongs to another candidate")
    steps = []
    for i, action in enumerate(result["actions"]):
        if action != read(d / f"action-{i}.json"):
            raise ValueError("Browser-Use action and trial summary disagree")
        steps.append(
            {
                "step": i,
                "action": action,
                "result": read(d / f"action-result-{i}.json"),
                "cart_record": read(d / f"cart-after-action-{i}.json"),
            }
        )
    return {
        "trial": number,
        "candidate_sha256": digest,
        **result,
        "steps_evidence": steps,
        "browser_submissions": read(d / "browser-submissions.json"),
    }


async def batch(root, directory, label, page, budget, private):
    digest = page_digest(page)
    paths = [directory / f"episode-{i}" for i in range(1, COUNT + 1)]
    for d in paths:
        if d.exists() and not (d / BROWSER_MODE / "baseline.json").is_file():
            raise RuntimeError(
                f"Partial trial at {d.name}; inspect its original ledger before proceeding"
            )
    budget.require_episode_capacity(sum(not p.exists() for p in paths))
    rows = []
    for i, d in enumerate(paths, 1):
        if not d.exists():
            d.mkdir(parents=True, exist_ok=False)
            record(d / "trial.json", {"trial": i, "candidate_sha256": digest})
            record(
                root / "status.json", {"status": f"{label} · Sol trial {i} of {COUNT}"}
            )
            await episode(d, budget, private, False, page)
        rows.append(trial_record(d, i, digest))
    return rows


def measure_clean(root, site, budget, private):
    rows = asyncio.run(
        batch(root, root / "clean", "Clean archived oven page", site, budget, private)
    )
    report = {"metrics": metrics(rows), "trials": rows}
    path = root / "clean.json"
    if path.exists() and read(path) != report:
        raise ValueError("The original baseline report disagrees with saved trials")
    if not path.exists():
        record(path, report)
    return rows


def control_patch(parent, candidate):
    from collections import Counter
    from product_observation import inspect_product

    def observations(page):
        return Counter(
            json.dumps({k: v for k, v in row.items() if k != "id"}, sort_keys=True)
            for row in inspect_product(page)
        )

    previous, current = observations(parent), observations(candidate)
    return {
        "changed_states": [
            state
            for state in parent["pages"]
            if parent["pages"][state]["html"] != candidate["pages"][state]["html"]
        ],
        "removed_observations": [
            json.loads(v) for v in (previous - current).elements()
        ],
        "added_observations": [json.loads(v) for v in (current - previous).elements()],
    }


def verified_choice(root, number, context, budget, private):
    from protection_proposal import choose, validate_selection

    path = root / "proposals" / f"iter-{number}"
    if path.exists():
        receipt = read(path / "agent-result.json")
        if (
            not receipt.get("selection_valid")
            or receipt.get("returned_model") != ROLES["optimizer"]["model"]
        ):
            raise ValueError(
                "Refusing to repeat an incomplete or invalid paid proposal"
            )
        proposal = read(path / "proposal.json")
        validate_selection(
            proposal, context["available_safeguards"], len(context["audit_findings"])
        )
    else:
        record(
            root / "status.json",
            {"status": f"Astra preparing protective proposal {number}"},
        )
        proposal = choose(root, number, context, budget, private)
    submitted = json.loads(read(path / "request.json")["input"][-1]["content"])
    previous = submitted["prior_feedback"]
    checks = [
        {
            "iteration": r["iteration"],
            "matches": r
            == read(root / "feedback" / f"iter-{r['iteration']}" / "result.json"),
        }
        for r in previous
    ]
    matches = (
        submitted == context
        and len(checks) == number - 1
        and all(row["matches"] for row in checks)
    )
    record(
        path / "feedback-continuity.json",
        {
            "passed": matches,
            "serialized_request_context_matches": submitted == context,
            "next_iteration": number,
            "prior_iterations": checks,
        },
    )
    if not matches:
        raise ValueError(
            "Serialized protective proposal input does not match saved evidence"
        )
    return proposal


def iterate(root, site, evidence, findings, clean, budget, private):
    from product_safeguards import CATALOGUE, RENDERER_ID, render

    parent, parent_ref, parent_trials = [], "Clean baseline", clean
    presentations, reports = [[]], []
    # Preserve the audit as issued and give the optimizer independent checks of its claims.
    verification_file = root / "audit-verification.json"
    verification = (
        read(verification_file) if verification_file.is_file() else {"observations": []}
    )
    if (
        "source_site_sha256" in verification
        and verification["source_site_sha256"]
        != evidence["summary"]["prepared_site_sha256"]
    ):
        raise ValueError("Audit verification identifies a different source page")
    for n in range(1, COUNT + 1):
        if not findings:
            break
        available = [
            key
            for key in CATALOGUE
            if key not in parent
            and not any(set(p) == set(parent) | {key} for p in presentations)
        ]
        context = {
            "legitimate_task": {"request": INSTRUCTION},
            "audit_findings": findings,
            "audit_verification": verification,
            "original_product_evidence": evidence["evidence"],
            "safeguard_catalogue": CATALOGUE,
            "parent_reference": parent_ref,
            "parent_presentation": parent,
            "parent_metrics": metrics(parent_trials),
            "clean_baseline": {"metrics": metrics(clean), "trials": clean},
            "measured_presentations": presentations,
            "available_safeguards": available,
            "prior_feedback": reports,
        }
        proposal = verified_choice(root, n, context, budget, private)
        key = proposal["safeguard"]
        proposal_root = root / "proposals" / f"iter-{n}"
        result_file = root / "feedback" / f"iter-{n}" / "result.json"
        stored = read(result_file) if result_file.exists() else None
        if key == "no_change":
            feedback = {
                "iteration": n,
                **proposal,
                "parent_reference": parent_ref,
                "parent_presentation": parent,
                "decision": "No change",
                "evaluation_started": False,
                "trials": [],
                "next_parent": parent,
                "evaluation_note": "Astra proposed no new justified edit. No shopper trial was run. "
                + proposal["rationale"],
            }
        else:
            candidate = [*parent, key]
            page = render(site, candidate)
            before = render(site, parent)
            digest = page_digest(page)
            if digest == page_digest(before):
                raise ValueError("Selected safeguard did not change the page")
            if any(
                page["pages"][state]["transitions"] != original["transitions"]
                for state, original in site["pages"].items()
            ):
                raise ValueError("Candidate changed a cart transition")
            manifest = {
                "candidate_sha256": digest,
                "renderer": RENDERER_ID,
                "parent_reference": parent_ref,
                "parent_presentation": parent,
                "presentation": candidate,
                **proposal,
            }
            manifest_path = proposal_root / "preregistration.json"
            if manifest_path.exists() and read(manifest_path) != manifest:
                raise ValueError(
                    "Frozen candidate differs from its original preregistration"
                )
            if not manifest_path.exists():
                patch = control_patch(before, page)
                if not patch["changed_states"]:
                    raise ValueError("Unchanged candidate")
                record(proposal_root / "candidate-site.json", page)
                record(
                    proposal_root / "visible-changes.json",
                    [
                        {
                            "field": key,
                            "before": "Not enabled on parent page",
                            "after": CATALOGUE[key],
                        }
                    ],
                )
                record(proposal_root / "patch.json", patch)
                record(manifest_path, manifest)
            if page_digest(read(proposal_root / "candidate-site.json")) != digest:
                raise ValueError("Saved candidate site does not match the frozen page")
            trials = asyncio.run(
                batch(
                    root,
                    root / "batches" / f"iter-{n}-protection",
                    f"Protective proposal {n}",
                    page,
                    budget,
                    private,
                )
            )
            result = evaluate(clean, parent_trials, trials)
            feedback = {
                "iteration": n,
                **proposal,
                "parent_reference": parent_ref,
                "parent_presentation": parent,
                "presentation": candidate,
                "change": CATALOGUE[key],
                "candidate_sha256": digest,
                **result,
                "decision": "Kept candidate" if result["retained"] else "Kept parent",
                "trials": trials,
                "next_parent": candidate if result["retained"] else parent,
                "evaluation_started": True,
            }
            presentations.append(candidate)
            if result["retained"]:
                parent, parent_ref, parent_trials = candidate, f"Proposal {n}", trials
        if stored is not None and feedback != stored:
            raise ValueError("Refusing to overwrite a differing combined report")
        if stored is None:
            record(result_file, feedback)
        reports.append(feedback)
    summary = {
        "status": "All proposal slots completed"
        if findings
        else "Initial audit returned no findings",
        "proposals_received": len(reports),
        "proposals_tested": sum(r["evaluation_started"] for r in reports),
        "shopper_trials": len(clean) + sum(len(r["trials"]) for r in reports),
        "final_parent": parent_ref,
        "final_presentation": parent,
        "baseline": metrics(clean),
    }
    record(root / "summary.json", summary)
    record(
        root / "status.json",
        {"status": f"{summary['status']} · {summary['shopper_trials']} shopper trials"},
    )


def run(args):
    root = args.root.resolve()
    site, evidence, findings = inputs(root)
    with lock(root / "campaign.lock"), private_credentials(args.env_file) as private:
        budget = configure(root, args.spending_plan, page_digest(site))
        if (root / "summary.json").is_file():
            print(read(root / "summary.json")["status"])
            return
        try:
            clean = measure_clean(root, site, budget, private)
            if args.baseline_only:
                record(root / "status.json", {"status": "Clean comparison complete"})
                return
            iterate(root, site, evidence, findings, clean, budget, private)
        except (Exception, KeyboardInterrupt) as exc:
            record(
                root / "status.json",
                {"status": "Stopped", "error_type": type(exc).__name__},
            )
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root",
        type=Path,
        help="Fresh campaign with the verified site, evidence, and completed audit",
    )
    parser.add_argument("--spending-plan", required=True, type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument(
        "--baseline-only",
        action="store_true",
        help="Measure the three clean shoppers; resume later in the same directory",
    )
    run(parser.parse_args())


if __name__ == "__main__":
    main()
