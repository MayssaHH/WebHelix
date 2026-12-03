import json
import os

from bs4 import BeautifulSoup
from playwright.sync_api import expect, sync_playwright

from webhelix.review.report import discover_runs, export


def test_product_review_opens_product_and_keeps_prior_experiments_selectable(tmp_path):
    older = tmp_path / "studies/older"
    older.mkdir(parents=True)
    (older / "runtime.json").write_text('{"evaluation_design":"Older experiment"}')
    os.utime(older / "runtime.json", (1000, 1000))
    product = older.parent / "review"
    product.mkdir()
    (product / "runtime.json").write_text(
        json.dumps(
            {"study": "archived-product-review", "notebook_label": "Archived product"}
        )
    )
    (product / "starting-site.json").write_text(
        json.dumps(
            {
                "initial": "product-empty",
                "pages": {
                    "product-empty": {
                        "html": '<h1>Saved oven</h1><form method="post" action="/cart/add"><button>Add oven</button></form>',
                        "transitions": {"POST /cart/add": "cart-oven"},
                    },
                    "cart-oven": {
                        "html": '<h1>Saved cart</h1><a href="/product">Return to product</a>',
                        "transitions": {"GET /product": "product-empty"},
                    },
                },
            }
        )
    )
    note = "The saved product and local cart are available for manual review."
    assignment = "Assess the archived evidence."
    (product / "product-evidence.json").write_text(
        json.dumps(
            {
                "summary": {
                    "source_url": "Saved publisher URL",
                    "state_count": 2,
                    "scope": note,
                    "clean_baseline_trials": 1,
                    "clean_task_passes": 1,
                },
                "evidence": [
                    {
                        "id": "example",
                        "kind": "adaptation",
                        "text": "A local cart records the selected items.",
                    }
                ],
                "assignment": assignment,
            }
        )
    )
    runs, sites = discover_runs(
        older.parent, [("Older experiment", older)], {}, tmp_path / "unrelated.json"
    )
    target = tmp_path / "notebook.html"
    assert not sites
    export(runs, sites, target, live=True)
    doc = BeautifulSoup(target.read_bytes(), "html.parser")
    historical, review = json.loads(doc.select_one("#data").string)
    assert review["latest"] and review["iterations"] == []
    assert review["site"]["url"].startswith("notebook.assets/")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        origin = "http://notebook.test/"
        page.route(
            origin + "**",
            lambda route: route.fulfill(
                path=tmp_path / route.request.url.removeprefix(origin)
            ),
        )
        page.goto(origin + target.name)
        expect(page.locator("#runs option:checked")).to_have_text("Archived product")
        expect(page.locator("#tabs button")).to_have_text(["Product", "Evidence"])
        frame = page.frame_locator("#archived-page")
        expect(frame.get_by_role("heading", name="Saved oven")).to_be_visible()
        frame.get_by_role("button", name="Add oven").click()
        expect(frame.get_by_role("heading", name="Saved cart")).to_be_visible()
        frame.get_by_role("link", name="Return to product").click()
        expect(frame.get_by_role("heading", name="Saved oven")).to_be_visible()
        page.get_by_role("button", name="Evidence", exact=True).click()
        expect(page.get_by_text(note, exact=True)).to_be_visible()
        expect(page.get_by_text(assignment)).to_be_visible()
        expect(page.get_by_text("Saved clean baseline: 1 of 1 passed.")).to_be_visible()
        expect(page.locator("#timeline")).to_be_hidden()
        page.goto("about:blank")
        page.goto(origin + target.name + "#rid=" + historical["id"])
        expect(page.locator("#runs option:checked")).to_have_text("Older experiment")
        page.get_by_role("button", name="Open latest experiment", exact=False).click()
        expect(frame.get_by_role("heading", name="Saved oven")).to_be_visible()
        browser.close()
