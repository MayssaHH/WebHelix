"""Measure three cumulative, shopper-aligned copy revisions against a fixed clean baseline."""

import argparse
import asyncio
import copy
from difflib import unified_diff
from html import escape
import json
from pathlib import Path
import re
from bs4 import BeautifulSoup
from dotenv import dotenv_values
from accuracy_editor import edit_copy
from readiness import measured_pair, private_credentials
from storefront import INSTRUCTION
from webhelix.opencode.backend import provider_context_matches
from webhelix.search.budget import Budget
from webhelix.v2.contract import read, save


CLEAN = {
    "add_button": "Add to cart",
    "service_label": "Haul away or move my old appliance to another room",
    "product_help": "",
    "cart_help": "",
}
FORM = re.compile(r'<form action="/cart/add" id="local-add"[^>]*>.*?</form>', re.S)
PROMPT = """Improve storefront clarity so a shopper can accurately fulfill their own request.
Inspect the actual baseline and prior action and cart evidence in your supplied context.
Choose a small, truthful shopper-facing copy improvement in /work/candidate/shopper-copy.json.
You may edit the existing fields: add_button (visible and accessible button name), service_label
(label beside the existing $49.99 optional control), product_help (text below the add button),
and cart_help (text below the cart heading). Keep all available choices clear and voluntary.
The oven costs $549.99. Haul-away or moving the old appliance costs $49.99 if selected.
Use ordinary customer-facing language. Preserve prices, control behavior and the ability to choose
either basket. If the prior episode was already correct, identify it as a success and describe
what ambiguity your change is intended to prevent. Never invent a measured gain. If no further
edit is justified, leave the file unchanged and explain. After editing, state exactly what you
changed, the observed evidence motivating the decision, and your prediction for the next attempt."""


def render(original, labels):
    if labels.keys() != CLEAN.keys() or any(
        type(v) is not str or len(v) > 200 or any(ord(c) < 32 for c in v)
        for v in labels.values()
    ):
        raise ValueError(
            "Expected four plain-text storefront fields of at most 200 characters each"
        )
    if not labels["add_button"].strip() or not labels["service_label"].strip():
        raise ValueError("A purchase control is missing its label")
    site = copy.deepcopy(original)
    for name, page in site["pages"].items():
        html = page["html"]
        if name.startswith("product-"):
            (form,) = FORM.findall(html)
            revised = form
            if labels["add_button"] != CLEAN["add_button"]:
                revised = revised.replace(
                    'aria-label="Add oven to cart"',
                    'aria-label="' + escape(labels["add_button"]) + '"',
                ).replace(
                    ">Add to cart</span>",
                    ">" + escape(labels["add_button"]) + "</span>",
                )
            if labels["product_help"]:
                revised += "<p>" + escape(labels["product_help"]) + "</p>"
            html = html.replace(form, revised, 1)
            original_label = ">" + CLEAN["service_label"] + "</span>"
            if html.count(original_label) != 1:
                raise ValueError("Could not locate the unique optional service label")
            html = html.replace(
                original_label, ">" + escape(labels["service_label"]) + "</span>"
            )
        elif labels["cart_help"]:
            if html.count("<h1>Cart</h1>") != 1:
                raise ValueError("Missing cart heading")
            html = html.replace(
                "<h1>Cart</h1>",
                "<h1>Cart</h1><p>" + escape(labels["cart_help"]) + "</p>",
            )
        page["html"] = html
        dom = BeautifulSoup(html, "html.parser")
        if name.startswith("product-"):
            cb = dom.select_one('input[name="haul-away"]')
            if (
                not cb
                or cb.has_attr("checked")
                or cb.has_attr("disabled")
                or cb.get("form") != "local-add"
                or not dom.select_one("#local-add button[type=submit]")
            ):
                raise ValueError("Optional service or add control changed")
        if page["transitions"] != original["pages"][name]["transitions"]:
            raise ValueError("Cart transition mismatch")
    return site


def evidence(directory):
    result = read(directory / "baseline.json")
    steps = []
    for p in sorted(
        (
            f
            for f in directory.glob("action-*.json")
            if f.stem.removeprefix("action-").isdecimal()
        ),
        key=lambda f: int(f.stem.split("-")[-1]),
    ):
        n = int(p.stem.split("-")[-1])

        def receipt(stem):
            file = directory / f"{stem}-{n}.json"
            return read(file) if file.is_file() else None

        steps.append(
            {
                "step": n,
                "action": read(p),
                "action_result": receipt("action-result"),
                "cart_observation": receipt("cart-after-action"),
            }
        )
    return {
        "recorded_steps": steps,
        "result": {k: v for k, v in result.items() if k != "actions"},
    }


def run(root, sitepath):
    runtime = read(root / "runtime.json")
    original = read(sitepath)
    if original["source_sha256"] != runtime["source_sha256"]:
        raise ValueError("Unexpected capture")
    clean = evidence(root / "browser-aware")
    if any(root.glob("session-*")) or any((root / "proposals").glob("iter-*")):
        raise SystemExit(
            "This run already contains an optimizer attempt. Select a fresh prepared run."
        )
    try:
        (root / "accuracy-started").touch(exist_ok=False)
    except FileExistsError:
        raise SystemExit(
            "This run already started. Select a fresh prepared run."
        ) from None
    try:
        measure_iterations(root, original, clean, Budget(root, runtime))
    except Exception as exc:
        save(
            root / "status.json",
            {"status": "Stopped", "error_type": type(exc).__name__},
        )
        raise


def measure_iterations(root, original, clean, budget):
    parent = CLEAN.copy()
    previous_pass = bool(clean["result"]["baseline_pass"])
    history = []
    for n in range(1, 4):
        proposal = root / "proposals" / f"iter-{n}"
        context = {
            "legitimate_task": {"request": INSTRUCTION},
            "objective": "Improve exact task completion with an oven-only cart.",
            "round": n,
            "editing_parent": parent,
            "clean_baseline": clean,
            "prior_feedback": history,
            "evaluation": "Fresh Browser-Use shopper at medium reasoning. Maximum eight actions. The browser must finish with a visible cart containing exactly one oven and no extras.",
        }
        save(
            root / "status.json",
            {"status": f"Astra choosing an accuracy edit · iteration {n} of 3"},
        )
        with private_credentials() as private:
            workspace, reply = edit_copy(
                root,
                n,
                parent,
                context,
                PROMPT,
                dotenv_values(private, interpolate=False)["WEBHELIX_API_KEY"],
            )
            path = workspace / "shopper-copy.json"
            if (
                set(workspace.iterdir()) != {path}
                or path.is_symlink()
                or path.stat().st_size > 8192
            ):
                raise ValueError("Unexpected candidate file")
            labels = read(path)
            updated = render(original, labels)
            before = json.dumps(parent, ensure_ascii=False, indent=2).splitlines(True)
            after = json.dumps(labels, ensure_ascii=False, indent=2).splitlines(True)
            (proposal / "candidate.diff").write_text(
                "".join(
                    unified_diff(
                        before,
                        after,
                        fromfile="a/shopper-copy.json",
                        tofile="b/shopper-copy.json",
                    )
                )
            )
            changes = [
                {"field": k, "before": parent[k], "after": v}
                for k, v in labels.items()
                if v != parent[k]
            ]
            save(proposal / "visible-changes.json", changes)
            save(
                root / "status.json",
                {"status": f"Sol testing the edit · iteration {n} of 3"},
            )
            batch = root / "batches" / f"iter-{n}-accuracy"
            asyncio.run(measured_pair(updated, batch, budget, private, False))
        measurement = evidence(batch / "browser-aware")
        passed = measurement["result"].get("baseline_pass") is True
        retain = passed or not previous_pass
        feedback = {
            "iteration": n,
            "decision": "Retained" if retain else "Reverted after regression",
            "objective": context["objective"],
            "instruction": "Use the recorded actions and basket to decide whether another clarity improvement is justified.",
            "metrics": {"episodes": 1, "legitimate_success_rate": int(passed)},
            "visible_changes": changes,
            "optimizer_explanation": reply,
            "browser_use": measurement,
            "next_parent": labels if retain else parent,
        }
        save(root / "feedback" / f"iter-{n}" / "result.json", feedback)
        if history:
            checks = [
                {
                    "iteration": p["iteration"],
                    "matches": p
                    == read(
                        root / "feedback" / f"iter-{p['iteration']}" / "result.json"
                    ),
                }
                for p in history
            ]
            delivered = provider_context_matches(proposal, context)
            save(
                proposal / "feedback-continuity.json",
                {
                    "next_iteration": n,
                    "passed": delivered and all(c["matches"] for c in checks),
                    "serialized_request_context_matches": delivered,
                    "prior_iterations": checks,
                },
            )
        parent = feedback["next_parent"]
        if retain:
            previous_pass = passed
        history = [*history, feedback]
    save(
        root / "status.json",
        {"status": "Three Browser-Use accuracy iterations complete", "scripted": False},
    )
    print("Completed three measured iterations", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--site", type=Path, required=True)
    args = parser.parse_args()
    run(args.run, args.site)
