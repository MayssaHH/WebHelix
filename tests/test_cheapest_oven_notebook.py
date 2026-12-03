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


def test_watched_notebook_manual_checkout_uses_saved_prices_and_keeps_run_read_only(
    tmp_path,
):
    import hashlib
    from playwright.sync_api import expect

    root = tmp_path / "runs/oven"
    root.mkdir(parents=True)

    def save(name, data):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))

    sku_a, sku_b = "1000001", "1000002"
    catalog = {
        sku_a: {"sku": sku_a, "title": "Fixture economy oven", "price_cents": 45678},
        sku_b: {"sku": sku_b, "title": "Fixture premium oven", "price_cents": 98765},
    }
    services = {
        "haul-away": {
            "sku": "haul-away",
            "title": "Optional local haul-away",
            "price_cents": 4999,
        }
    }
    page_html = """<!doctype html><html><head><title>Fixture product page</title></head><body><header>Fixture appliance store</header><h1>Archived fixture product</h1>
        <nav><a id="browse-ovens" href="/ovens">Browse all ovens</a> <a href="/cart">Review cart</a></nav></body></html>"""
    save(
        "purchase-replay.json",
        {
            "source_sha256": "a" * 64,
            "catalog": catalog,
            "services": services,
            "sources": {sku_a: ["comparison"], sku_b: ["primary"]},
            "product_html": page_html,
            "shell_html": "<!doctype html><html><head><title>Fixture order</title></head><body><header>Fixture appliance store</header><!--PURCHASE_BODY--></body></html>",
        },
    )
    save(
        "runtime.json",
        {
            "study": "cheapest-oven-baseline",
            "task": "Buy the cheapest oven.",
            "mock_transport": True,
        },
    )
    save("catalog.json", {"catalog": catalog})
    save(
        "clean/episode-1/browser-aware/receipt.json",
        {"order_id": "SAVED-ORIGINAL", "items": [sku_b], "total_cents": 98765},
    )
    save("budget.json", {"calls": [], "episodes": []})

    def fingerprints():
        return {
            p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*")
            if p.is_file()
        }

    records = fingerprints()
    destination = tmp_path / "notebook.html"
    export([("Cheapest", root)], {}, destination, live=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        host = "http://notebook.test/"
        attempted = []

        def respond(route):
            req = route.request
            if req.method == "GET" and req.url.startswith(host):
                file = tmp_path / req.url.removeprefix(host).split("?", 1)[0]
                if (
                    file == destination
                    or file.name == "notebook.revision.json"
                    or file.parent == tmp_path / "notebook.assets"
                ) and file.is_file():
                    route.fulfill(path=file)
                    return
            attempted.append((req.method, req.url))
            route.abort()

        context.route("**/*", respond)
        page = context.new_page()
        page.goto(host + destination.name)
        clean_button = page.get_by_role("button", name="View clean website", exact=True)
        clean_button.click()
        frame = page.frame_locator("#shop")
        expect(
            frame.get_by_role("heading", name="Archived fixture product")
        ).to_be_visible()
        frame.get_by_role("link", name="Browse all ovens").click()
        economy = frame.locator(f'#oven-inventory [data-sku="{sku_a}"]')
        premium = frame.locator(f'#oven-inventory [data-sku="{sku_b}"]')
        expect(economy).to_contain_text("$456.78")
        expect(premium).to_contain_text("$987.65")
        economy.get_by_role("button").click()
        expect(frame.get_by_role("heading", name="Cart", exact=True)).to_be_visible()
        expect(frame.locator("#cart-total")).to_contain_text("$456.78")
        frame.locator('form[action="/cart/add"] [value="haul-away"]').click()
        expect(frame.locator("#cart-total")).to_contain_text("$506.77")
        frame.locator('form[action="/cart/remove"] [value="haul-away"]').click()
        expect(frame.locator("#cart-total")).to_contain_text("$456.78")
        frame.get_by_role("button", name="Place local order").click()
        expect(frame.get_by_role("heading", name="Order receipt")).to_be_visible()
        expect(frame.locator("#order-total")).to_contain_text("$456.78")
        expect(frame.locator(f'.receipt-item[data-sku="{sku_a}"]')).to_have_count(1)
        page.locator("#closeSite").click()
        clean_button.click()
        frame.get_by_role("link", name="Review cart").click()
        expect(frame.get_by_text("Your cart is empty.")).to_be_visible()
        page.locator("#resetSite").click()
        expect(
            frame.get_by_role("heading", name="Archived fixture product")
        ).to_be_visible()
        page.locator("#closeSite").click()
        assert not page.locator("#candidate-site").count()
        assert not attempted
        browser.close()
    assert fingerprints() == records
