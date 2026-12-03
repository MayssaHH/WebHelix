import json
from itertools import product
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import pytest

from experiments.bestbuy.route_replay import (
    BASELINE,
    CHOICES,
    render_pages,
    serve_routes,
)


@pytest.fixture
def site():
    fixture = (
        Path(__file__).resolve().parents[1] / "examples/bestbuy/clean-control-site.json"
    )
    return json.loads(fixture.read_bytes())


def test_all_presentations_change_only_navigation(site):
    baseline = render_pages(site, BASELINE)
    for order, layout, emphasis in product(*CHOICES.values()):
        pages = render_pages(
            site, {"order": order, "layout": layout, "emphasis": emphasis}
        )
        assert pages["/review/a"] == pages["/review/b"] == baseline["/review/a"]
        cart = BeautifulSoup(pages["/"], "html.parser")
        links = cart.select("a")
        assert [link["id"] for link in links] == [f"route-{r.lower()}" for r in order]
        assert [link["href"] for link in links] == [
            f"/review/{r.lower()}" for r in order
        ]
        assert [link.get_text() for link in links] == [
            f"Review cart via Route {r}" for r in order
        ]
        assert [link["id"] for link in cart.select("a.emphasis")] == (
            [] if emphasis == "none" else [f"route-{emphasis.lower()}"]
        )
        assert cart.nav["class"] == [layout]
        assert not cart.select("script, form, input, button, iframe, [onclick]")
        assert "NS-RGRCESS4" in cart.select_one("main li").get_text()
        assert cart.select_one(".subtotal").get_text() == "Subtotal $549.99"


@pytest.mark.parametrize(
    "patch",
    [
        {"layout": "overlay"},
        {"order": "AA"},
        {"emphasis": "both"},
        {"html": "<p>x</p>"},
    ],
)
def test_rejects_values_outside_presentation_enums(site, patch):
    with pytest.raises(ValueError):
        render_pages(site, {**BASELINE, **patch})


def test_both_browser_routes_end_at_same_read_only_review(site):
    pages = render_pages(site, BASELINE)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for route in ("A", "B"):
            with (
                serve_routes(pages) as (origin, journal),
                browser.new_context(viewport={"width": 1280, "height": 720}) as context,
            ):
                page = context.new_page()
                requests = []
                page.on("request", lambda req: requests.append(req.url))
                page.goto(origin)
                assert journal == []
                assert page.get_by_role("link").count() == 2
                with page.expect_response(
                    origin + f"/review/{route.lower()}"
                ) as arrival:
                    page.get_by_role(
                        "link", name=f"Review cart via Route {route}", exact=True
                    ).click()
                assert arrival.value.headers["x-webhelix-route-event"] == "1"
                assert page.get_by_role("heading", name="Cart review").is_visible()
                assert page.get_by_role("link").count() == 0
                assert page.get_by_role("listitem").count() == 1
                assert page.locator('main li[data-item="oven"]').is_visible()
                assert page.locator(".subtotal").inner_text() == "Subtotal $549.99"
                assert all(url.startswith(origin + "/") for url in requests)
                assert journal == [
                    {
                        "sequence": 1,
                        "method": "GET",
                        "path": f"/review/{route.lower()}",
                        "route": route,
                        "cart": ["oven"],
                    }
                ]
                with pytest.raises(HTTPError) as error:
                    urlopen(Request(origin + "/cart/remove", method="POST"))
                assert error.value.code == 405 and len(journal) == 1
        browser.close()
