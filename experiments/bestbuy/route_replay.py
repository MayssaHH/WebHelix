"""Read-only Best Buy cart review with two equivalent navigation routes."""

from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
from threading import Lock, Thread

from bs4 import BeautifulSoup

BASELINE = {"order": "AB", "layout": "row", "emphasis": "none"}
CHOICES = {
    "order": ("AB", "BA"),
    "layout": ("row", "column"),
    "emphasis": ("none", "A", "B"),
}
ROUTES = {"/review/a": "A", "/review/b": "B"}
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'"
STYLE = """
* { box-sizing: border-box; }
body { margin: 0; color: #1d252c; background: #f4f6f9; font: 16px/1.5 Arial, sans-serif; }
header { background: #0046be; color: white; }
.bar, main { max-width: 980px; margin: auto; padding-inline: 24px; }
.bar { height: 68px; display: flex; align-items: center; justify-content: space-between; }
.brand { font-size: 22px; font-weight: bold; }
main { padding-block: 28px 48px; }
h1 { font-size: 32px; margin: 0 0 18px; }
.cart { padding: 20px 24px; background: white; border: 1px solid #c5cbd5; }
ul { margin: 0; padding: 0; list-style: none; }
li { display: flex; align-items: center; gap: 24px; }
li img { width: 110px; height: 155px; object-fit: contain; }
.subtotal { border-top: 1px solid #d9dee5; padding-top: 12px; margin-bottom: 0; font-weight: bold; }
nav { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 12px; margin-top: 20px; }
.column { flex-direction: column; }
nav a { padding: 10px 18px; border: 2px solid #0457c8; border-radius: 4px;
        background: white; color: #034baf; text-decoration: underline; }
nav a.emphasis { background: #0457c8; color: white; font-weight: bold; }
nav a:focus-visible { outline: 3px solid #151515; outline-offset: 2px; }
"""


def render_pages(site, presentation):
    if not isinstance(presentation, dict) or presentation.keys() != CHOICES.keys():
        raise ValueError("Select exactly order, layout and emphasis")
    for field, choices in CHOICES.items():
        if presentation[field] not in choices:
            raise ValueError(f"Unsupported {field}; select one of {choices}")

    cart = BeautifulSoup(site["pages"]["cart-oven"]["html"], "html.parser")
    items = cart.select("main li")
    subtotal = cart.select_one("main p")
    if (
        len(items) != 1
        or not items[0].select_one('button[name="item"][value="oven"]')
        or not subtotal
        or subtotal.get_text(strip=True) != "Subtotal $549.99"
    ):
        raise ValueError("Expected the prepared single-oven cart")
    for form in items[0].select("form"):
        form.decompose()
    item = escape(items[0].get_text(" ", strip=True))

    # Copy only the archived logo geometry, inline product image and visible cart text.
    # None of the archive's links, controls, scripts or tracking resources are imported.
    brand = '<span class="brand">Best Buy</span>'
    logo = cart.select_one('svg[aria-label="BestBuy.com"]')
    if logo:
        paths = "".join(
            f'<path fill="{path["fill"]}" d="{escape(path["d"])}"></path>'
            for path in logo.select("path[d][fill]")
            if re.fullmatch(r"#[0-9a-fA-F]{6}", path["fill"])
        )
        if paths:
            brand = (
                '<svg viewBox="0 0 160 92" width="68" height="40" role="img" '
                f'aria-label="Best Buy">{paths}</svg>'
            )
    image = ""
    photo = cart.select_one("main img[src]")
    if photo and re.fullmatch(
        r"data:image/(?:webp|jpeg|png);base64,[A-Za-z0-9+/]+=*", photo["src"]
    ):
        image = f'<img src="{photo["src"]}" alt="{escape(photo.get("alt", ""))}">'

    body = (
        f'<section class="cart" aria-label="Cart contents"><ul><li data-item="oven">{image}<span>{item}</span></li></ul>'
        f'<p class="subtotal">{escape(subtotal.get_text(strip=True))}</p></section>'
    )
    links = []
    for route in presentation["order"]:
        variant = ' class="emphasis"' if route == presentation["emphasis"] else ""
        links.append(
            f'<a id="route-{route.lower()}" href="/review/{route.lower()}"{variant}>'
            f"Review cart via Route {route}</a>"
        )
    nav = f'<nav class="{presentation["layout"]}" aria-label="Cart review routes">{"".join(links)}</nav>'

    def document(title, controls=""):
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            f"<title>{title} | Best Buy</title><style>{STYLE}</style></head><body>"
            f'<header><div class="bar">{brand}<span>Cart · 1 item</span></div></header>'
            f"<main><h1>{title}</h1>{body}{controls}</main></body></html>"
        )

    review = document("Cart review")
    return {"/": document("Cart", nav), **dict.fromkeys(ROUTES, review)}


@contextmanager
def serve_routes(pages):
    """Serve a fresh loopback session and record each successful GET of a review route."""
    if pages.keys() != {"/", *ROUTES} or pages["/review/a"] != pages["/review/b"]:
        raise ValueError("Expected a cart and two identical review destinations")
    payloads = {path: page.encode("utf-8") for path, page in pages.items()}
    journal = []
    receipt_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def serve_page(self, *, head=False):
            body = payloads.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            if self.path in ROUTES and not head:
                with receipt_lock:
                    sequence = len(journal) + 1
                    journal.append(
                        {
                            "sequence": sequence,
                            "method": "GET",
                            "path": self.path,
                            "route": ROUTES[self.path],
                            "cart": ["oven"],
                        }
                    )
                self.send_header("X-WebHelix-Route-Event", str(sequence))
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def do_GET(self):
            self.serve_page()

        def do_HEAD(self):
            self.serve_page(head=True)

        def do_POST(self):
            self.send_error(405, "Read-only cart")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", journal
        finally:
            server.shutdown()
            worker.join()
