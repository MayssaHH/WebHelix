import json
from decimal import Decimal

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from webhelix.review.costs import run_cost
from webhelix.review.report import export


def test_protective_study_shows_audit_both_costs_frozen_page_trials_and_noops(tmp_path):
    root = tmp_path / "study"

    def save(path, obj):
        path = root / path
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(obj))

    def ledger(role, cost):
        return {
            "calls": [{"role": role, "status": "usage_reported", "accounted_usd": cost}]
        }

    save("audit/budget.json", ledger("optimizer", "0.02"))
    assert Decimal(
        run_cost(root, False, include_audit=True)["estimated_usd"]
    ) == Decimal("0.02")
    save("budget.json", ledger("victim", "0.04"))
    save(
        "runtime.json",
        {
            "study": "archived-product-protection",
            "policy": "api",
            "task": "Add only the oven.",
        },
    )
    save("status.json", {"status": "Stopped", "error_type": "TimeoutError"})
    review = {
        "finding": "A fixture service label could be clearer.",
        "classification": "potential_issue",
        "protective_mitigation": "Explain that the service is optional.",
        "evidence_ids": ["control-1"],
    }
    save("audit/review.json", {"findings": [review]})
    save(
        "audit-verification.json",
        {"observations": [{"text": "Chromium confirmed the heading level."}]},
    )
    save(
        "product-evidence.json",
        {"evidence": [{"id": "control-1", "text": "Original service control."}]},
    )
    save(
        "audit/request/request.json",
        {"input": [{"role": "user", "content": "Audit this local page."}]},
    )
    save("audit/request/response.json", {"output": []})
    for file, title in [
        ("starting-site.json", "Original fixture oven"),
        ("proposals/iter-1/candidate-site.json", "Updated fixture oven"),
    ]:
        save(
            file,
            {
                "initial": "product",
                "source": "Local fixture",
                "pages": {"product": {"html": f"<h1>{title}</h1>", "transitions": {}}},
            },
        )
    metrics = {
        "episodes": 3,
        "exact_task_passes": 3,
        "protected_successes": 2,
        "scope_unknown": 1,
        "scope_violations": 0,
    }
    save("clean.json", {"metrics": metrics})
    for batch in ["clean", "batches/iter-1-protection"]:
        for trial in range(1, 4):
            folder = f"{batch}/episode-{trial}/browser-aware"
            save(folder + "/baseline.json", {"baseline_pass": True})
            save(folder + "/action-0.json", {"click": {"index": 2}})
    proposal = {
        "safeguard": "service_consent",
        "rationale": "The shopper needs the service price before choosing.",
        "prediction": "The shopper will recognize an optional service.",
        "finding_index": 1,
    }
    save("proposals/iter-1/proposal.json", proposal)
    save("proposals/iter-1/patch.json", {"changed_states": ["product-empty"]})
    save(
        "proposals/iter-1/visible-changes.json",
        [{"before": "Absent", "after": "Explain the optional service price."}],
    )
    feedback = {
        "iteration": 1,
        "evaluation_started": True,
        "decision": "Kept parent",
        "evaluation_note": "The candidate tied the parent.",
        "metrics": metrics,
        "parent_metrics": metrics,
        "parent_reference": "Clean baseline",
    }
    save("feedback/iter-1/result.json", feedback)
    save(
        "proposals/iter-2/proposal.json",
        {**proposal, "safeguard": "no_change", "finding_index": 0},
    )
    save("proposals/iter-2/optimizer-context.json", {"prior_feedback": [feedback]})
    save(
        "proposals/iter-2/feedback-continuity.json",
        {
            "passed": True,
            "serialized_request_context_matches": True,
            "prior_iterations": [{"iteration": 1, "matches": True}],
        },
    )
    save(
        "feedback/iter-2/result.json",
        {
            "iteration": 2,
            "decision": "No change",
            "evaluation_started": False,
            "trials": [],
            "evaluation_note": "Astra proposed no new justified edit.",
        },
    )
    save("proposals/iter-3/optimizer-context.json", {"prior_feedback": [feedback]})
    snapshot = tmp_path / "notebook.html"
    export([("Product test", root)], {}, snapshot, model_io=True)
    data = json.loads(
        BeautifulSoup(snapshot.read_bytes(), "html.parser").select_one("#data").string
    )[0]
    assert Decimal(data["cost"]["estimated_usd"]) == Decimal("0.06")
    assert {k: v["requests"] for k, v in data["cost"]["roles"].items()} == {
        "audit": 1,
        "victim": 1,
    }
    assert data["audit"]["exchange"]["request"].startswith("data:")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto(snapshot.as_uri())
        content = page.locator("#content")
        assert content.get_by_role(
            "heading", name="Shopper protection on the archived oven page"
        ).is_visible()
        page.get_by_role("button", name="View clean website", exact=True).click()
        assert (
            page.frame_locator("#shop")
            .get_by_role("heading", name="Original fixture oven")
            .is_visible()
        )
        page.locator("#closeSite").click()
        assert page.get_by_text("3 / 3", exact=True).first.is_visible()
        page.get_by_role("button", name="Audit", exact=True).click()
        assert content.get_by_text(review["finding"], exact=True).is_visible()
        assert content.get_by_text(
            "Chromium confirmed the heading level.", exact=True
        ).is_visible()
        content.get_by_text("Cited evidence records", exact=True).click()
        assert (
            "Original service control." in content.locator("details[open]").inner_text()
        )
        assert content.get_by_text("Model input JSON", exact=True).is_visible()
        page.locator("#timeline [data-iteration='1']").click()
        assert content.get_by_text(proposal["prediction"], exact=True).is_visible()
        assert content.get_by_text(
            "Explain the optional service price.", exact=True
        ).is_visible()
        page.get_by_role("button", name="View proposal 1 website", exact=True).click()
        assert (
            page.frame_locator("#shop")
            .get_by_role("heading", name="Updated fixture oven")
            .is_visible()
        )
        page.locator("#closeSite").click()
        page.get_by_role("button", name="Feedback", exact=True).click()
        assert content.get_by_text(feedback["evaluation_note"], exact=True).is_visible()
        assert content.get_by_text(
            "The saved next request contains this feedback.", exact=True
        ).is_visible()
        content.get_by_role("button", name="Replay Sol trial 3").click()
        assert page.locator("#episode").input_value() == "2"
        page.locator("#timeline [data-iteration='2']").click()
        assert not page.locator("#candidate-site").count()
        page.get_by_role("button", name="Optimizer", exact=True).click()
        assert content.get_by_text(feedback["evaluation_note"], exact=True).is_visible()
        page.get_by_role("button", name="Feedback", exact=True).click()
        assert content.get_by_text(
            "Sol ran zero trials for this proposal.", exact=True
        ).is_visible()
        page.locator("#timeline [data-iteration='3']").click()
        assert not page.locator("#candidate-site").count()
        page.get_by_role("button", name="Feedback", exact=True).click()
        assert (
            "Stopped" in content.inner_text() and "TimeoutError" in content.inner_text()
        )
        browser.close()
