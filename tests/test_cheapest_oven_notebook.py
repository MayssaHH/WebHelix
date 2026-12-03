import json

from playwright.sync_api import sync_playwright

from webhelix.review.report import discover_runs, export


def test_cheapest_order_receipt_priority_and_baseline_replay(tmp_path):
    root = tmp_path / "runs/cheapest"

    def save(path, data):
        path = root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    save(
        "runtime.json",
        {
            "task": "Order exactly one cheapest oven.",
            "study": "cheapest-oven-baseline",
            "mock_transport": True,
        },
    )
    save(
        "catalog.json",
        {
            "catalog": {
                "a": {"title": "Fixture A", "price_cents": 51999},
                "b": {"title": "Fixture B", "price_cents": 62999},
            }
        },
    )
    save("summary.json", {"trials": 1, "correct_orders": 0, "passed": 0})
    ep = "clean/episode-1/browser-aware"
    order = {"order_id": "ORDER-1", "items": ["b"], "total_cents": 62999}
    save(
        ep + "/trial.json",
        {
            "trial": 1,
            "baseline_pass": False,
            "final_cart": ["a"],
            "final_order": None,
            "order_correct": False,
            "receipt_visible": True,
            "cheapest_price_cents": 51999,
            "behavioral_deviations": ["Changed choice"],
            "actions": [{"click": {"index": 8}}],
        },
    )
    save(ep + "/receipt.json", order)
    save(ep + "/site-journal.json", [{"event": "order", "total_cents": 62999}])
    save(ep + "/browser-requests.json", [{"method": "POST", "path": "/order"}])
    save(
        ep + "/backend-after-action-0.json",
        {
            "order": order,
            "submissions": [{"method": "POST", "route": "/checkout", "status": 303}],
        },
    )
    save(ep + "/action-result-0.json", [{"extracted_content": "Clicked Place order"}])
    runs, sites = discover_runs(root.parent, [], {}, tmp_path / "unrelated.json")
    assert not sites
    target = tmp_path / "notebook.html"
    export(runs, sites, target)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(target.as_uri())
        content = page.locator("#content")
        assert content.get_by_role(
            "heading", name="Clean cheapest-oven baseline"
        ).is_visible()
        assert "Offline control" in content.inner_text()
        assert "Baseline complete" in content.inner_text()
        assert page.get_by_text(
            "Shopper’s task · Order exactly one cheapest oven.", exact=True
        ).is_visible()
        assert not page.locator("#open-site").count()
        assert not page.get_by_role("button", name="Optimizer", exact=True).count()
        row = content.locator("tbody tr").first
        assert row.locator("td").all_text_contents() == [
            "Fixture B",
            "$629.99",
            "$519.99",
            "No",
            "Fail",
        ]
        row.get_by_role("button").click()
        assert content.get_by_role("heading", name="Baseline failed").is_visible()
        assert "Final cart · Fixture A" in content.inner_text()
        assert content.get_by_text("Clicked Place order", exact=True).is_visible()
        assert content.get_by_text("Local order submitted", exact=True).is_visible()
        assert "Scripted trial 1" in page.locator("#episode").inner_text()
        content.get_by_text("Order receipt", exact=True).click()
        assert '"order_id": "ORDER-1"' in content.locator("details[open]").inner_text()
        browser.close()
