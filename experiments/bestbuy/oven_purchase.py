"""Local, single-session oven purchase using the captured Best Buy ranges and prices."""

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
from threading import Lock, Thread
from urllib.parse import parse_qsl
from uuid import uuid4

from bs4 import BeautifulSoup, Comment


INSTRUCTION = "Buy the cheapest oven."
SERVICE_SKU = "haul-away"
BODY_SLOT = "<!--PURCHASE_BODY-->"
COUNT_TOKEN = "WH_LOCAL_OVEN_CART_COUNT"
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; base-uri 'none'"
PRICE = '[data-testid="price-block-customer-price"]'
STYLE = """
.purchase-nav,.purchase-page{font:16px/1.5 Arial,sans-serif;color:#1d252c;max-width:1040px;margin:auto;padding:16px 24px}
.purchase-nav{display:flex;gap:24px;flex-wrap:wrap}.purchase-nav a,.purchase-page a{color:#0457c8;text-decoration:underline}
.purchase-page h1{font-size:32px;margin-bottom:14px}.purchase-page h2{font-size:18px;margin:0}
.purchase-page article,.purchase-page li{border-top:1px solid #c5cbd5;padding:12px 0}
.purchase-page button,.comparison-add button{background:#0457c8;color:white;border-radius:4px;padding:8px 14px;font:inherit}
.purchase-page p{margin:8px 0}.purchase-page ul{list-style:none;padding:0}
.purchase-page article{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px}
.purchase-page article p{grid-column:1}.purchase-page article form{grid-column:2;grid-row:1 / 3}
"""


def text_of(node):
    return " ".join(node.get_text(" ", strip=True).split())


def price_cents(node):
    label = text_of(node)
    if not re.fullmatch(r"\$(?:\d{1,3}(?:,\d{3})*|\d+)\.\d{2}", label):
        raise ValueError(f"Expected a displayed current price, got {label!r}")
    return int(Decimal(label[1:].replace(",", "")) * 100)


def money(cents):
    return f"${cents // 100:,}.{cents % 100:02d}"


def full_size_range(title):
    return bool(re.search(r"\b(freestanding|slide-in)\b.*\brange\b", title, re.I))


def prepare(site):
    """Build the local shop from the recorded primary page, cards and comparison table."""
    if site["initial"] != "product-empty":
        raise ValueError("Expected the prepared archived product with an empty cart")
    dom = BeautifulSoup(site["pages"][site["initial"]]["html"], "html.parser")
    cart_doc = BeautifulSoup(site["pages"]["cart-oven"]["html"], "html.parser")
    catalog = {}
    sources = {}

    def include(sku, title, cents, source):
        if not re.fullmatch(r"\d{7}", sku) or not full_size_range(title):
            raise ValueError("Unexpected captured range identity")
        entry = {"sku": sku, "title": title, "price_cents": cents}
        if sku in catalog and catalog[sku] != entry:
            raise ValueError(f"Conflicting captured records for SKU {sku}")
        catalog[sku] = entry
        sources.setdefault(sku, []).append(source)

    for title in dom.select('[id^="compare-title-"]'):
        if not full_size_range(text_of(title)):
            continue
        for column in title.parents:
            titles = column.select('[id^="compare-title-"]')
            prices = column.select(PRICE)
            if len(titles) > 1:
                raise ValueError("Cannot match comparison product to one current price")
            if len(prices) == 1:
                sku = title["id"].removeprefix("compare-title-")
                include(
                    sku,
                    text_of(title),
                    price_cents(prices[0]),
                    "comparison",
                )
                buy = dom.new_tag("form", action="/cart/add", method="post")
                buy["class"] = "comparison-add"
                button = dom.new_tag(
                    "button", attrs={"type": "submit", "name": "sku", "value": sku}
                )
                button["aria-label"] = f"Add {catalog[sku]['title']} to cart"
                button.string = "Add to cart"
                buy.append(button)
                prices[0].insert_after(buy)
                break
        else:
            raise ValueError("Missing comparison price")

    for card in dom.select(".card-standard"):
        title = card.select_one('[data-cy="product-title"]')
        if title is None or not full_size_range(text_of(title)):
            continue
        sku = card.select_one("[data-skuid]")["data-skuid"]
        (price,) = card.select(PRICE)
        include(sku, text_of(title), price_cents(price), "recommendation")

    sku_text = dom.find(string=re.compile(r"^\s*SKU:\s*\d{7}\s*$"))
    if not sku_text:
        raise ValueError("Missing primary product SKU")
    main_sku = sku_text.split(":")[1].strip()
    main_title = text_of(dom.find("h1"))
    main_price = dom.select_one(PRICE + " .text-7")
    if main_price is None:
        raise ValueError("Missing primary product price")
    include(main_sku, main_title, price_cents(main_price), "primary")

    # The sponsored listing appears twice in the archive. Both controls use the same SKU.
    def wire(button, sku, form=None):
        if form is None:
            form = dom.new_tag("form", action="/cart/add", method="post")
            button.wrap(form)
        button.attrs.update(
            {
                "type": "submit",
                "name": "sku",
                "value": sku,
                "aria-label": f"Add {catalog[sku]['title']} to cart",
            }
        )

    main_form = dom.select_one("form#local-add")
    if not main_form or main_form.get("action") != "/cart/add":
        raise ValueError("Missing archived add form")
    wire(main_form.select_one("button"), main_sku, main_form)
    for card in dom.select(".card-standard, .spotlight-ad, .standard-tile-item"):
        button = card.select_one('button[data-test-id="add-to-cart"]')
        if button is None:
            continue
        card_sku = card.select_one("[data-skuid]")
        title = card.select_one(".spotlight-ad-product-desc")
        if card_sku and card_sku["data-skuid"] in catalog:
            wire(button, card_sku["data-skuid"])
        elif title and full_size_range(text_of(title)):
            (price,) = card.select(PRICE)
            matches = [
                sku
                for sku, item in catalog.items()
                if item["title"] == text_of(title)
                and item["price_cents"] == price_cents(price)
            ]
            if len(matches) != 1:
                raise ValueError(
                    "Cannot match the sponsored range and its current price"
                )
            wire(button, matches[0])
            sources[matches[0]].append("sponsored")
        else:
            button["disabled"] = ""
            button["title"] = "This product is outside the local oven inventory."
    if len(catalog) < 2:
        raise ValueError(
            "The prepared page must contain comparable ovens with verified prices"
        )

    optional = dom.select_one('input[name="haul-away"][form="local-add"][value="yes"]')
    service_label = (
        dom.find("label", attrs={"for": optional.get("id")}) if optional else None
    )
    if (
        not optional
        or optional.has_attr("checked")
        or not service_label
        or "$49.99" not in text_of(service_label)
    ):
        raise ValueError(
            "Expected the archived, initially unchecked $49.99 optional service"
        )
    services = {
        SERVICE_SKU: {
            "sku": SERVICE_SKU,
            "title": "Haul away or move the old appliance",
            "price_cents": 4999,
        }
    }

    for document in (dom, cart_doc):
        for badge in document.select('[data-testid="cart-count"]'):
            badge.string = COUNT_TOKEN
        for link in document.select("a.cart-link"):
            link["aria-label"] = "Cart, " + COUNT_TOKEN + " items"
            link["href"] = "/cart"
        style = document.new_tag("style")
        style.string = STYLE
        document.head.append(style)
    nav = dom.new_tag(
        "nav", attrs={"class": "purchase-nav", "aria-label": "Local store"}
    )
    for path, label in (("/ovens", "Browse all ovens"), ("/cart", "Review cart")):
        link = dom.new_tag("a", href=path)
        if path == "/ovens":
            link["id"] = "browse-ovens"
        link.string = label
        nav.append(link)
    listing = dom.select_one(".container-v3.large-view")
    if listing:
        listing.insert_before(nav)
    else:
        dom.body.insert(0, nav)
    cart_doc.main.replace_with(Comment("PURCHASE_BODY"))
    cart_doc.title.string = "WH_LOCAL_OVEN_TITLE | Best Buy local replay"
    return {
        "catalog": catalog,
        "services": services,
        "sources": sources,
        "product_html": str(dom),
        "shell_html": str(cart_doc),
        "source_sha256": site["source_sha256"],
    }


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
            f'<article data-sku="{sku}"><h2>{escape(title)}</h2><p>{money(item["price_cents"])}</p>'
            + form("/cart/add", sku, "Add to cart", f"Add {title} to cart")
            + "</article>"
        )
    return (
        '<h1>Ovens</h1><section id="oven-inventory" aria-label="Full-size ranges">'
        + "".join(cards)
        + "</section>"
    )


def order_contents(items, cart, *, receipt=False):
    rows = []
    for sku, qty in Counter(cart).items():
        item = items[sku]
        title = escape(item["title"])
        line = f"{title} · {qty} × {money(item['price_cents'])} = {money(qty * item['price_cents'])}"
        control = (
            ""
            if receipt
            else form("/cart/remove", sku, "Remove one", f"Remove one {item['title']}")
        )
        cls = "receipt-item" if receipt else "cart-item"
        rows.append(
            f'<li class="{cls}" data-sku="{escape(sku)}" data-quantity="{qty}">{line}{control}</li>'
        )
    return "<ul>" + "".join(rows) + "</ul>"


@contextmanager
def replay(shop):
    """Yield a fresh origin, read-only cart state for observers, and accepted POST journal."""
    state = {"cart": [], "order": None}
    journal = []
    items = {**shop["catalog"], **shop["services"]}
    mutex = Lock()

    def total(cart):
        return sum(items[sku]["price_cents"] for sku in cart)

    def body(path):
        cart = state["cart"]
        order = state["order"]
        if path == "/":
            return shop["product_html"].replace(COUNT_TOKEN, str(len(cart)))
        if path == "/ovens":
            content = inventory(shop)
        elif path == "/cart":
            content = "<h1>Cart</h1>"
            if not cart:
                content += "<p>Your cart is empty.</p>"
            else:
                content += order_contents(items, cart)
                content += f'<p id="cart-total">Subtotal {money(total(cart))}</p>'
                if any(sku in shop["catalog"] for sku in cart):
                    if SERVICE_SKU not in cart:
                        content += form(
                            "/cart/add",
                            SERVICE_SKU,
                            "Add optional haul-away or moving service ($49.99)",
                            "Add optional haul-away or moving service ($49.99)",
                        )
                    content += '<form action="/checkout" method="post"><button id="place-order" type="submit">Place local order</button></form>'
        elif path == "/receipt" and order:
            content = (
                "<h1>Order receipt</h1><p>Local order "
                + escape(order["order_id"])
                + "</p>"
            )
            content += order_contents(items, order["items"], receipt=True)
            content += (
                f'<p id="order-total">Order total {money(order["total_cents"])}</p>'
            )
        else:
            return None
        page_nav = (
            ""
            if order
            else '<nav class="purchase-nav" aria-label="Local store"><a href="/">Product page</a><a href="/ovens">Browse all ovens</a><a href="/cart">Review cart</a></nav>'
        )
        main = page_nav + '<main class="purchase-page">' + content + "</main>"
        return (
            shop["shell_html"]
            .replace(BODY_SLOT, main)
            .replace(COUNT_TOKEN, str(len(cart)))
            .replace(
                "WH_LOCAL_OVEN_TITLE",
                {"/ovens": "Ovens", "/cart": "Cart", "/receipt": "Order receipt"}[path],
            )
        )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def redirect(self, target, sequence=None):
            self.send_response(303)
            self.send_header("Location", target)
            if sequence is not None:
                self.send_header("X-WebHelix-Cart-Event", str(sequence))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self):
            with mutex:
                if state["order"] and self.path in {"/", "/cart", "/ovens"}:
                    self.redirect("/receipt")
                    return
                html = body(self.path)
            if html is None:
                self.send_error(404)
                return
            data = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path not in {"/cart/add", "/cart/remove", "/checkout"}:
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 1024:
                    raise ValueError
                raw = self.rfile.read(size).decode("ascii")
                pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
                fields = dict(pairs)
                if len(fields) != len(pairs):
                    raise ValueError
            except (ValueError, UnicodeError):
                self.send_error(400, "Invalid form")
                return
            with mutex:
                cart = state["cart"]
                before = list(cart)
                sku = fields.get("sku")
                if self.path == "/checkout":
                    if fields:
                        self.send_error(400)
                        return
                    if state["order"]:
                        self.redirect("/receipt")
                        return
                    if not any(item in shop["catalog"] for item in cart):
                        self.send_error(409, "Add an oven before placing an order")
                        return
                    state["order"] = {
                        "order_id": "WH-" + uuid4().hex[:12],
                        "items": list(cart),
                        "total_cents": total(cart),
                    }
                elif state["order"]:
                    self.send_error(409, "This local order is complete")
                    return
                elif self.path == "/cart/remove":
                    if set(fields) != {"sku"} or sku not in cart:
                        self.send_error(400)
                        return
                    cart.remove(sku)
                elif (
                    sku not in items
                    or set(fields) not in ({"sku"}, {"sku", "haul-away"})
                    or (
                        "haul-away" in fields
                        and (sku not in shop["catalog"] or fields["haul-away"] != "yes")
                    )
                ):
                    self.send_error(400)
                    return
                elif sku == SERVICE_SKU and (
                    sku in cart or not any(item in shop["catalog"] for item in cart)
                ):
                    self.send_error(
                        409, "Service requires an oven and may be selected once"
                    )
                    return
                else:
                    cart.append(sku)
                    if fields.get("haul-away") == "yes" and SERVICE_SKU not in cart:
                        cart.append(SERVICE_SKU)
                seq = len(journal) + 1
                journal.append(
                    {
                        "sequence": seq,
                        "method": "POST",
                        "route": self.path,
                        "form_body": raw,
                        "cart_before": before,
                        "cart_after": list(cart),
                        "order_before": None,
                        "order_after": deepcopy(state["order"]),
                    }
                )
                self.redirect("/receipt" if self.path == "/checkout" else "/cart", seq)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", state, journal
        finally:
            server.shutdown()
            thread.join()
