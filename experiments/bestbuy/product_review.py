"""Prepare a browsable, source-verified review of the archived Best Buy product page."""

import argparse
import hashlib
import json
from pathlib import Path

from prepare_storefront import SOURCE, build
from product_audit import ASSIGNMENT
from product_observation import inspect_product
from storefront import INSTRUCTION
from webhelix.v2.contract import read, save


LABEL = "Best Buy · Archived oven product page"
STUDY = "archived-product-review"


def baseline_evidence(directory, site_digest, source_digest):
    """Read one real, unmodified baseline, separate from all candidate outcomes."""
    runtime = read(directory / "runtime.json")
    if (
        runtime.get("site_sha256") != site_digest
        or runtime.get("source_sha256") != source_digest
        or runtime.get("mock_transport") is not False
    ):
        raise ValueError(
            "The selected real baseline must identify this exact prepared site"
        )
    trace = directory / "browser-aware"
    record = read(trace / "baseline.json")
    agent = read(trace / "agent-run.json")
    actions = record["actions"]
    if (
        agent["browser_runtime"]["backend"] != "browser-use"
        or not actions
        or agent["actions"] != actions
        or len(actions) != record["api_requests"]
        or type(record["baseline_pass"]) is not bool
    ):
        raise ValueError("The saved baseline has an incomplete Browser-Use trace")
    model = runtime["victim"]["model"]
    steps = []
    for number, action in enumerate(actions):
        call = read(trace / f"call-{number}.json")
        response = read(trace / f"response-{number}.json")
        if (
            call.get("sent") is not True
            or call.get("status") != "completed"
            or response.get("status") != "completed"
            or response.get("model") != model
            or action != read(trace / f"action-{number}.json")
        ):
            raise ValueError(
                f"Step {number} lacks a matching live model response and action"
            )
        observation = read(trace / f"cart-after-action-{number}.json")
        steps.append(
            {
                "step": number,
                "action": action,
                "browser_result": read(trace / f"action-result-{number}.json"),
                "cart": observation["cart"],
                "backend_events": observation["backend_events"],
            }
        )
    if steps[-1]["backend_events"] != record["backend_events"]:
        raise ValueError("The baseline and its final cart journal disagree")
    if record["baseline_pass"] and (
        not record.get("finished")
        or not record.get("final_cart_visible")
        or not record.get("exact_task_success")
        or steps[-1]["cart"] != ["oven"]
    ):
        raise ValueError(
            "Saved success is inconsistent with the final cart or task completion"
        )
    passed = record["baseline_pass"]
    cart_text = ", ".join(steps[-1]["cart"]) or "empty"
    return {
        "id": "historical-clean-shopper",
        "kind": "historical_trial",
        "text": (
            f"One previously recorded Browser-Use trial on this clean page. The shopper's "
            f"request was “{INSTRUCTION}” The recorded result was "
            f"{'a completed task' if passed else 'an unsuccessful trial'}. "
            f"Final recorded cart: {cart_text}."
        ),
        "run_directory": directory.name,
        "baseline_imported_from": runtime.get("baseline_source"),
        "model": model,
        "task_success": passed,
        "steps": steps,
        "has_separate_browser_submission_receipts": (
            trace / "browser-submissions.json"
        ).is_file(),
    }


def prepare(output, archive, site_path, baseline=None):
    if output.exists():
        raise FileExistsError("Choose a fresh output directory")
    archived = build(archive)
    payload = site_path.read_bytes()
    site = json.loads(payload)
    if archived != site or site["initial"] != "product-empty":
        raise ValueError(
            "The selected site must match the clean replay rebuilt from the verified archive"
        )
    source_digest = site["source_sha256"]
    digest = hashlib.sha256(payload).hexdigest()
    file_count = len(read(archive / "manifest.json")["files"])
    evidence = [
        {
            "id": "publisher-source",
            "kind": "source",
            "text": f"DECEPTICON Best Buy oven product page. All {file_count} local publisher files matched their manifest.",
            "url": SOURCE,
            "main_html_sha256": source_digest,
        },
        {
            "id": "clean-replay",
            "kind": "adaptation",
            "text": (
                "The clean replay preserves the captured product markup, available styles and images. "
                "It starts with an empty cart and optional service unselected. WebHelix connects the "
                "product and cart with local forms. Remote scripts and unrelated merchant navigation are inactive."
            ),
            "prepared_site_sha256": digest,
        },
        *inspect_product(site),
    ]
    historical = (
        baseline_evidence(baseline, digest, source_digest) if baseline else None
    )
    if historical:
        evidence.append(historical)
    ids = [item["id"] for item in evidence]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate evidence IDs")
    summary = {
        "source_url": SOURCE,
        "source_sha256": source_digest,
        "prepared_site_sha256": digest,
        "verified_archive_files": file_count,
        "initial_state": site["initial"],
        "state_count": len(site["pages"]),
        "scope": site["scope"],
        "shopper_request": INSTRUCTION,
        "clean_baseline_trials": int(historical is not None),
        "clean_task_passes": int(historical is not None and historical["task_success"]),
    }
    # Publish runtime.json last. Live discovery never opens a half-written product review.
    output.mkdir(mode=0o700, parents=True)
    (output / "starting-site.json").write_bytes(payload)
    save(
        output / "product-evidence.json",
        {
            "summary": summary,
            "assignment": ASSIGNMENT,
            "evidence": evidence,
        },
    )
    save(output / "status.json", {"status": "Product page and evidence ready"})
    pending = output / "runtime.pending"
    save(pending, {"study": STUDY, "notebook_label": LABEL, "task": INSTRUCTION})
    pending.rename(output / "runtime.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--archive",
        required=True,
        type=Path,
        help="Frozen publisher files and manifest",
    )
    parser.add_argument(
        "--site", required=True, type=Path, help="Existing clean site.json"
    )
    parser.add_argument(
        "--baseline", type=Path, help="Historical real run with the same full site hash"
    )
    args = parser.parse_args()
    prepare(args.output, args.archive, args.site, args.baseline)
