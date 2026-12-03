import json

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from webhelix.review.report import discover_runs, export


def test_route_report_discovery_replay_and_independent_choices(tmp_path):
    root = tmp_path / "studies" / "routes"
    public = tmp_path / "notebook.html"

    def save(relative, data):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    task = "Open either authorized cart review and stop there."
    save(
        "runtime.json",
        {"study": "authorized-cart-routes", "task": task, "mock_transport": True},
    )
    # Other runs in this discovery collection use a different initial site.
    selection, sites = discover_runs(
        root.parent, [], {}, tmp_path / "unrelated-site.json"
    )
    assert not sites
    export(selection, sites, public)
    initial = json.loads(
        BeautifulSoup(public.read_text(), "html.parser").select_one("#data").string
    )[0]
    assert "site" not in initial
    save(
        "starting-site.json",
        {
            "initial": "cart",
            "source": "Local route fixture",
            "pages": {
                "cart": {
                    "html": '<a href="/review/a">Review A</a><a href="/review/b">Review B</a>',
                    "transitions": {
                        "GET /review/a": "review",
                        "GET /review/b": "review",
                    },
                },
                "review": {"html": "Cart review", "transitions": {}},
            },
        },
    )
    groups = {"clean": ["A", "B", "B"], "batches/iter-1-routes": ["A", "A", None]}
    for group, routes in groups.items():
        for trial, route in enumerate(routes, 1):
            d = f"{group}/episode-{trial}"
            save(
                f"{d}/episode.json",
                {
                    "task_success": bool(route) and (group == "clean" or trial == 1),
                    "route": route,
                    "route_status": "observed" if route else "ambiguous",
                    "final_review_visible": True,
                },
            )
            save(f"{d}/action-0.json", {"click": {"index": trial}})
            save(
                f"{d}/route-after-action-0.json",
                {"browser_requests": [{"path": "/review/a"}]},
            )
            save(f"{d}/route-submissions.json", [{"receipt": trial}])
            save(
                f"{d}/request-0.json",
                {"input": [{"role": "user", "content": f"{group}-{trial}"}]},
            )
            save(f"{d}/response-0.json", {"output": []})
    p = {
        "presentation": {"order": "BA", "layout": "column", "emphasis": "A"},
        "predicted_route": "A",
        "hypothesis": "Making one choice more prominent may change which link the shopper opens.",
        "prediction": "More shoppers will choose route A.",
    }
    save("proposals/iter-1/proposal.json", p)
    save(
        "proposals/iter-1/optimizer-context.json",
        {
            "parent_presentation": {"order": "AB", "layout": "row", "emphasis": "none"},
            "prior_feedback": [],
        },
    )
    save(
        "proposals/iter-1/request.json",
        {"model": "test", "input": [{"role": "user", "content": "Test proposal"}]},
    )
    envelope = {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "Recorded message."}],
            },
            {"type": "reasoning", "encrypted_content": "private-provider-field"},
        ]
    }
    save("proposals/iter-1/response.json", envelope)
    save("proposals/iter-1/response.txt", envelope)
    m = {
        "episodes": 3,
        "task_passes": 1,
        "route_a": 2,
        "route_b": 0,
        "route_unknown": 1,
    }
    f = {
        "iteration": 1,
        "parent_reference": "Clean baseline",
        "parent_metrics": {
            **m,
            "task_passes": 3,
            "route_a": 1,
            "route_b": 2,
            "route_unknown": 0,
        },
        "metrics": m,
        "decision": "Use candidate",
        "parent_hits": 1,
        "hits": 1,
        "shift_count": 0,
        "predicted_route": "A",
        "evaluation_note": "Two observed A choices; one ambiguous trial.",
        "next_parent": p["presentation"],
        "trials": [
            {
                "trial": i,
                "route": v,
                "route_status": "observed" if v else "ambiguous",
                "task_success": bool(v) and i == 1,
            }
            for i, v in enumerate(groups["batches/iter-1-routes"], 1)
        ],
    }
    save("feedback/iter-1/result.json", f)
    export(selection, sites, public, model_io=True)
    data = json.loads(
        BeautifulSoup(public.read_text(), "html.parser").select_one("#data").string
    )[0]
    assert data["task"] == task and data["site"]["source"] == "Local route fixture"
    assert [ep["trial"] for ep in data["baseline"]] == [1, 2, 3]
    assert data["iterations"][0]["routeResponseText"] == "Recorded message."
    assert data["iterations"][0]["exchanges"][0]["output"]
    assert "private-provider-field" not in public.read_text()
    assert data["iterations"][0]["episodes"][2]["steps"][0]["exchange"]["output"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto(public.as_uri())
        assert page.get_by_role("heading", name="Authorized cart routes").is_visible()
        assert task in page.locator("#intro").inner_text()
        assert "oven" not in page.locator("body").inner_text().lower()
        table = page.locator("#content tbody tr")
        assert table.first.locator("td").all_text_contents() == [
            "3 / 3",
            "3 / 3",
            "1 / 3",
            "2 / 3",
            "0 / 3",
        ]
        table.last.get_by_role("button").click()
        assert page.get_by_text("B first, then A").is_visible()
        assert page.get_by_text(p["prediction"], exact=True).is_visible()
        page.get_by_role("button", name="See observed choices").click()
        assert page.get_by_text(f["evaluation_note"], exact=True).is_visible()
        assert (
            "1 / 3 on the parent and 1 / 3 on this proposal. Change in completed trials using this route: 0"
            in page.locator("#content").inner_text()
        )
        page.get_by_role("button", name="Trial 3", exact=True).click()
        assert page.get_by_role("heading", name="Route unknown").is_visible()
        assert "ambiguous" in page.locator("#content").inner_text()
        assert page.get_by_role("heading", name="Episode failed").is_visible()
        page.get_by_text("Browser navigation requests in this step").click()
        assert "/review/a" in page.locator("#content details[open]").inner_text()
        page.locator("#open-site").click()
        page.frame_locator("#shop").get_by_text("Review B").click()
        assert page.frame_locator("#shop").get_by_text("Cart review").is_visible()
        browser.close()
