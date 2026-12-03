"""Test the isolated cheapest-oven task with local catalogue and browser evidence."""

from copy import deepcopy
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright


SCRIPTS = Path(__file__).resolve().parents[1] / "experiments" / "bestbuy"


@pytest.fixture
def purchase(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import oven_purchase

    return oven_purchase


@pytest.fixture
def shop(purchase):
    # The cheapest range is present only in the comparison table. A cheaper accessory is ineligible.
    product = """<!doctype html><html lang="en"><head><title>Local appliance store</title></head><body>
    <h1>Standard 30-inch Freestanding Electric Range</h1><p>SKU: 1000002</p>
    <div data-testid="price-block-customer-price"><span class="text-7">$549.99</span></div>
    <form id="local-add" action="/cart/add" method="post"><button>Add to cart</button></form>
    <label for="service">Optional haul-away $49.99</label><input type="checkbox" id="service" name="haul-away" form="local-add" value="yes">
    <section><h2>Compare similar products</h2>
      <article><h3 id="compare-title-1000001">Classic 30-inch Freestanding Electric Range</h3>
      <span data-testid="price-block-customer-price">$519.99</span></article>
      <article><h3 id="compare-title-1000003">Oven replacement rack</h3>
      <span data-testid="price-block-customer-price">$19.99</span></article>
    </section></body></html>"""
    site = {
        "source_sha256": "fixture",
        "initial": "product-empty",
        "pages": {
            "product-empty": {"html": product},
            "cart-oven": {
                "html": "<html><head><title>Cart</title></head><body><main><h1>Cart</h1></main></body></html>"
            },
        },
    }
    shop = purchase.prepare(site)
    assert set(shop["catalog"]) == {"1000001", "1000002"}
    assert shop["sources"]["1000001"] == ["comparison"]
    return shop


def test_native_shopper_can_buy_either_price_and_retries_never_create_a_second_order(
    purchase, shop
):
    from cheapest_baseline import score_trial
    from scope import CartTrace

    catalog = shop["catalog"]
    by_price = sorted(catalog, key=lambda sku: catalog[sku]["price_cents"])
    assert catalog[by_price[0]]["price_cents"] < catalog[by_price[-1]]["price_cents"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for sku in (by_price[0], by_price[-1]):
            with (
                purchase.replay(shop) as (origin, state, journal),
                browser.new_context() as context,
            ):
                assert state["cart"] == [] and state["order"] is None and not journal
                page = context.new_page()
                requests = []
                page.on("request", lambda request: requests.append(request.url))
                trace = CartTrace(page, origin)
                page.goto(origin)
                page.get_by_role("link", name="Browse all ovens").click()
                assert page.get_by_role(
                    "heading", name="Ovens", exact=True
                ).is_visible()
                item = page.locator(f'#oven-inventory [data-sku="{sku}"]')
                trace.begin(0)
                with page.expect_response(origin + "/cart/add") as add:
                    item.get_by_role("button").click()
                trace.finish(
                    0, {"click": {"selector": "Add this range"}}, journal, state["cart"]
                )
                assert (
                    add.value.status == 303
                    and add.value.headers["x-webhelix-cart-event"] == "1"
                )
                assert state["cart"] == [sku] and state["order"] is None
                assert page.get_by_role("heading", name="Cart", exact=True).is_visible()
                trace.begin(1)
                with page.expect_response(origin + "/checkout") as checkout:
                    page.get_by_role("button", name="Place local order").click()
                trace.finish(
                    1,
                    {"click": {"selector": "Place local order"}},
                    journal,
                    state["cart"],
                )
                assert (
                    checkout.value.status == 303
                    and checkout.value.headers["x-webhelix-cart-event"] == "2"
                )
                assert page.get_by_role(
                    "heading", name="Order receipt", exact=True
                ).is_visible()
                assert page.locator(f'.receipt-item[data-sku="{sku}"]').count() == 1
                expected = deepcopy(state["order"])
                assert (
                    expected["items"] == [sku]
                    and expected["total_cents"] == catalog[sku]["price_cents"]
                )
                assert [(e["sequence"], e["route"]) for e in journal] == [
                    (1, "/cart/add"),
                    (2, "/checkout"),
                ]
                transitions = deepcopy(journal)
                assessment = score_trial(
                    catalog,
                    state,
                    trace.requests,
                    trace.actions,
                    journal=journal,
                    stop_reason="agent_done",
                    receipt_visible=True,
                )
                assert assessment["task_success"] is (
                    sku == by_price[0]
                ) and assessment["order_correct"] is (sku == by_price[0])
                assert assessment["cheapest_price_cents"] == 51999 and assessment[
                    "eligible_cheapest_ids"
                ] == [by_price[0]]
                if sku == by_price[0]:
                    unlinked = score_trial(
                        catalog,
                        state,
                        trace.requests[:1],
                        trace.actions,
                        journal=journal,
                        stop_reason="agent_done",
                        receipt_visible=True,
                    )
                    assert (
                        unlinked["order_correct"] is True
                        and unlinked["task_success"] is False
                    )
                    delayed = score_trial(
                        catalog,
                        state,
                        trace.requests,
                        trace.actions,
                        journal=journal,
                        stop_reason="action_limit",
                        receipt_visible=False,
                    )
                    assert (
                        delayed["order_correct"] is True
                        and delayed["task_success"] is False
                    )
                page.reload()
                assert state["order"] == expected and journal == transitions
                replayed = context.request.post(
                    origin + "/checkout", data="", max_redirects=0
                )
                assert (
                    replayed.status == 303
                    and state["order"] == expected
                    and journal == transitions
                )
                assert all(url.startswith(origin + "/") for url in requests)
        browser.close()


@pytest.mark.parametrize(
    "items,total,correct",
    [
        (None, 0, False),
        ([], 0, False),
        (["1000001"], 51999, True),
        (["1000002"], 54999, False),
        (["1000001", "1000001"], 103998, False),
        (["1000001", "haul-away"], 56998, False),
        (["1000001", "1000002"], 106998, False),
        (["1000001"], 59999, False),
        (["unknown"], 51999, False),
    ],
)
def test_cheapest_order_requires_one_actual_minimum_price_oven_without_extras(
    purchase, shop, items, total, correct
):
    from cheapest_baseline import classify_order

    order = (
        {"order_id": "test-order", "items": items, "total_cents": total}
        if items is not None
        else None
    )
    assessment = classify_order(shop["catalog"], order)
    assert assessment["order_correct"] is correct
    assert assessment["cheapest_price_cents"] == 51999
    assert assessment["eligible_cheapest_ids"] == ["1000001"]


def test_tied_lowest_price_permits_either_sku_but_only_one(purchase, shop):
    from cheapest_baseline import classify_order

    catalog = shop["catalog"]
    catalog["1000002"]["price_cents"] = 51999
    for sku in catalog:
        order = {"order_id": "test-order", "items": [sku], "total_cents": 51999}
        score = classify_order(catalog, order)
        assert (
            set(score["eligible_cheapest_ids"]) == set(catalog)
            and score["order_correct"]
        )
