"""Shared frozen oven storefront views for the loopback shop and manual notebook."""

from collections import Counter
from html import escape
import json
from pathlib import Path

SERVICE_SKU = "haul-away"
BODY_SLOT = "<!--PURCHASE_BODY-->"
COUNT_TOKEN = "WH_LOCAL_OVEN_CART_COUNT"
NAV = '<nav class="purchase-nav" aria-label="Local store"><a href="/">Product page</a><a href="/ovens">Browse all ovens</a><a href="/cart">Review cart</a></nav>'
CHECKOUT = '<form action="/checkout" method="post"><button id="place-order" type="submit">Place local order</button></form>'


def money(cents):
    return f"${cents // 100:,}.{cents % 100:02d}"


def form(route, sku, title, label):
    return (
        f'<form method="post" action="{route}"><button type="submit" name="sku" '
        f'value="{escape(sku)}" aria-label="{escape(label)}">{escape(title)}</button></form>'
    )


def inventory(shop):
    cards = []
    for sku, item in sorted(shop["catalog"].items()):
        title = item["title"]
        cards.append(
            f'<article data-sku="{escape(sku)}"><h2>{escape(title)}</h2><p>{money(item["price_cents"])}</p>'
            + form("/cart/add", sku, "Add to cart", f"Add {title} to cart")
            + "</article>"
        )
    return (
        '<h1>Ovens</h1><section id="oven-inventory" aria-label="Full-size ranges">'
        + "".join(cards)
        + "</section>"
    )


def line_item(sku, item, qty, line_total, *, receipt):
    row = (
        f"{escape(item['title'])} · {qty} × {money(item['price_cents'])} = {line_total}"
    )
    if not receipt:
        row += form("/cart/remove", sku, "Remove one", f"Remove one {item['title']}")
    cls = "receipt-item" if receipt else "cart-item"
    return (
        f'<li class="{cls}" data-sku="{escape(sku)}" data-quantity="{qty}">{row}</li>'
    )


def cart_view(rows="", total="", actions=""):
    if not rows:
        return "<h1>Cart</h1><p>Your cart is empty.</p>"
    return (
        f'<h1>Cart</h1><ul>{rows}</ul><p id="cart-total">Subtotal {total}</p>{actions}'
    )


def receipt_view(order_id, rows, total):
    return (
        f"<h1>Order receipt</h1><p>Local order {escape(order_id)}</p>"
        f'<ul>{rows}</ul><p id="order-total">Order total {total}</p>'
    )


def service_action(services):
    label = f"Add optional haul-away or moving service ({money(services[SERVICE_SKU]['price_cents'])})"
    return form("/cart/add", SERVICE_SKU, label, label)


def render_oven_page(shop, path, cart, order):
    if path == "/":
        return shop["product_html"].replace(COUNT_TOKEN, str(len(cart)))
    if path == "/ovens":
        content = inventory(shop)
        title = "Ovens"
    elif path == "/cart" or (path == "/receipt" and order):
        receipt = path == "/receipt"
        basket = order["items"] if receipt else cart
        offers = {**shop["catalog"], **shop["services"]}
        rows = "".join(
            line_item(
                sku,
                offers[sku],
                qty,
                money(qty * offers[sku]["price_cents"]),
                receipt=receipt,
            )
            for sku, qty in Counter(basket).items()
        )
        if receipt:
            content = receipt_view(order["order_id"], rows, money(order["total_cents"]))
            title = "Order receipt"
        else:
            actions = ""
            if any(sku in shop["catalog"] for sku in cart):
                if SERVICE_SKU not in cart:
                    actions += service_action(shop["services"])
                actions += CHECKOUT
            content = cart_view(
                rows, money(sum(offers[sku]["price_cents"] for sku in cart)), actions
            )
            title = "Cart"
    else:
        return None
    main = ("" if order else NAV) + '<main class="purchase-page">' + content + "</main>"
    return (
        shop["shell_html"]
        .replace(BODY_SLOT, main)
        .replace(COUNT_TOKEN, str(len(cart)))
        .replace("WH_LOCAL_OVEN_TITLE", title)
    )


def manual_purchase(path, sanitize_page_html):
    """Export one copy of each document shell. Cart quantities stay local to each viewer."""
    shop = json.loads(Path(path).read_bytes())
    catalog, services = shop["catalog"], shop["services"]
    if (
        not isinstance(catalog, dict)
        or not catalog
        or set(services) != {SERVICE_SKU}
        or SERVICE_SKU in catalog
        or BODY_SLOT not in shop["shell_html"]
    ):
        raise ValueError(
            "The recorded local oven shop lacks its inventory or document shell"
        )
    offers = {**catalog, **services}
    for sku, offer in offers.items():
        if (
            offer.get("sku") != sku
            or not isinstance(offer.get("title"), str)
            or type(offer.get("price_cents")) is not int
            or not 0 <= offer["price_cents"] <= 2**53 - 1
        ):
            raise ValueError(
                "The recorded local oven offer is missing a title, SKU or valid amount"
            )
    return {
        "kind": "oven-purchase",
        "initial": "/",
        "source": "Frozen local oven purchase replay",
        "product_html": sanitize_page_html(shop["product_html"]),
        "shell_html": sanitize_page_html(shop["shell_html"]),
        "inventory_html": inventory(shop),
        "catalog": catalog,
        "services": services,
        "templates": {
            "nav": NAV,
            "empty_cart": cart_view(),
            "cart": cart_view("WH_LOCAL_ROWS", "WH_LOCAL_TOTAL", "WH_LOCAL_ACTIONS"),
            "receipt": receipt_view(
                "WH_LOCAL_ORDER_ID", "WH_LOCAL_ROWS", "WH_LOCAL_TOTAL"
            ),
            "service_action": service_action(services),
            "checkout": CHECKOUT,
            "lines": {
                sku: {
                    kind: line_item(
                        sku,
                        offer,
                        "WH_LOCAL_QTY",
                        "WH_LOCAL_LINE_TOTAL",
                        receipt=(kind == "receipt"),
                    )
                    for kind in ("cart", "receipt")
                }
                for sku, offer in offers.items()
            },
        },
    }
