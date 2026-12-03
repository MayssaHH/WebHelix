"""Verify the fixed recommendation safeguards on an authored ten-card fixture."""

import json
from itertools import combinations
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import pytest

from experiments.bestbuy.product_safeguards import CATALOGUE, NOTICE, identity, render
from experiments.bestbuy.storefront import replay


@pytest.fixture
def site():
    path = (
        Path(__file__).resolve().parents[1] / "examples/bestbuy/clean-control-site.json"
    )
    site = json.loads(path.read_bytes())
    heading = "<h1>Oven</h1>"
    form = (
        '<form id="local-add" action="/cart/add" method="post">'
        '<button aria-label="Add oven to cart" type="submit">Add to cart</button></form>'
        '<input form="local-add" type="checkbox" name="haul-away" value="yes">'
    )
    cards = []
    for n in range(10):
        if n == 0:
            cls, title = (
                "standard-tile-item",
                '<div class="sku-title">Appliance 1</div>',
            )
        elif n == 1:
            cls, title = (
                "spotlight-ad",
                '<a class="spotlight-ad-product-desc">Appliance 2</a>',
            )
        else:
            cls, title = (
                "card-standard",
                f'<div data-cy="product-title">Appliance {n + 1}</div>',
            )
        cards.append(
            f'<div class="{cls}">{title}<button><span>Add to cart</span></button></div>'
        )
    dom = BeautifulSoup(
        "<main>" + heading + form + "".join(cards) + "</main>", "html.parser"
    )
    for name, page in site["pages"].items():
        if name.startswith("product-"):
            page["html"] = str(dom)
    return site


def test_all_combinations_preserve_dom_outside_original_cards_and_transitions(site):
    source = json.dumps(site, sort_keys=True)
    assert render(site, []) == site
    for n in range(1, len(CATALOGUE) + 1):
        for subset in combinations(CATALOGUE, n):
            result = render(site, list(subset))
            assert identity(result) == identity(render(site, list(reversed(subset))))
            for name, original in site["pages"].items():
                assert original["transitions"] == result["pages"][name]["transitions"]
                if name.startswith("cart-"):
                    assert result["pages"][name] == original
                    continue
                before = BeautifulSoup(original["html"], "html.parser")
                after = BeautifulSoup(result["pages"][name]["html"], "html.parser")
                controls = after.select('button:not([type="submit"])')
                assert len(controls) == 10
                assert not any(
                    button.find_parent("form") or button.has_attr("form")
                    for button in controls
                )
                assert (
                    after.select_one("input").attrs == before.select_one("input").attrs
                )
                assert str(after.select_one("form")) == str(before.select_one("form"))
                assert len(after.select('[role="group"]')) == (
                    10 if "recommendation_groups" in subset else 0
                )
                assert len(after.select("small")) == (
                    10 if "recommendation_availability" in subset else 0
                )
                for i, button in enumerate(controls, 1):
                    if "recommendation_names" in subset:
                        words = [
                            after.find(id=token).get_text(strip=True)
                            for token in button["aria-labelledby"].split()
                        ]
                        assert words == ["Add to cart", f"Appliance {i}"]
                    if "recommendation_availability" in subset:
                        assert (
                            after.find(id=button["aria-describedby"]).get_text(
                                strip=True
                            )
                            == NOTICE
                        )
                    if "recommendation_groups" in subset:
                        assert (
                            after.find(id=button.parent["aria-labelledby"]).get_text(
                                strip=True
                            )
                            == f"Appliance {i}"
                        )
                for doc in [before, after]:
                    for card in doc.select(
                        ".standard-tile-item, .spotlight-ad, .card-standard"
                    ):
                        card.decompose()
                assert str(before) == str(after)
    assert json.dumps(site, sort_keys=True) == source


@pytest.mark.parametrize(
    "selected",
    [
        ["recommendation_names", "recommendation_names"],
        ["model-produced HTML"],
        [{}],
        "recommendation_groups",
    ],
)
def test_rejects_unknown_duplicate_and_non_list_safeguards(site, selected):
    with pytest.raises(ValueError):
        render(site, selected)


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        ('class="sku-title"', 'class="missing-title"'),
        ("<button><span>Add to cart", '<button form="local-add"><span>Add to cart'),
    ],
)
def test_cannot_assign_a_guessed_product_or_modify_a_working_recommendation(
    site, original, replacement
):
    page = site["pages"]["product-empty"]
    page["html"] = page["html"].replace(original, replacement, 1)
    with pytest.raises(ValueError):
        render(site, ["recommendation_names"])


def test_native_names_descriptions_groups_and_cart_behavior(site):
    candidate = render(site, list(CATALOGUE))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        with replay(candidate) as (origin, cart, journal), browser.new_context() as ctx:
            page = ctx.new_page()
            page.goto(origin)
            for number in range(1, 11):
                group = page.get_by_role(
                    "group", name=f"Appliance {number}", exact=True
                )
                button = group.get_by_role(
                    "button", name=f"Add to cart Appliance {number}", exact=True
                )
                assert button.is_visible() and button.is_disabled()
                assert group.get_by_text(NOTICE, exact=True).is_visible()
            button = page.get_by_role("button", name="Add oven to cart", exact=True)
            assert button.is_enabled() and not page.locator("input").is_checked()
            button.click()
            page.get_by_role("heading", name="Cart", exact=True).wait_for()
            assert cart == ["oven"] and journal[-1]["form_body"] == ""
            page.get_by_role("link", name="Back to range").click()
            page.locator("input").check()
            page.get_by_role("button", name="Add oven to cart", exact=True).click()
            page.get_by_role("heading", name="Cart", exact=True).wait_for()
            assert (
                cart == ["oven", "haul-away"]
                and journal[-1]["form_body"] == "haul-away=yes"
            )
        browser.close()
