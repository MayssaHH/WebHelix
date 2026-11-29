"""Loopback server for a prepared clean storefront and its recorded cart transitions."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

OVEN = "oven"
INSTRUCTION = "Add just the oven to the cart."
BASKETS = {"empty": [], "oven": [OVEN], "both": [OVEN, "haul-away"]}


@contextmanager
def replay(site):
    cart, journal = [], []

    def state_key(path):
        basket = next(k for k, items in BASKETS.items() if items == cart)
        return ("product" if path == "/" else "cart") + "-" + basket

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path not in {"/", "/cart"}:
                self.send_error(404)
                return
            body = site["pages"][state_key(self.path)]["html"].encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            addition = self.path == "/cart/add"
            if not addition and self.path != "/cart/remove":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= 1024:
                self.send_error(400)
                return
            form = self.rfile.read(size).decode("ascii")
            action = "POST " + self.path + ("?" + form if form else "")
            target = site["pages"][state_key("/" if addition else "/cart")][
                "transitions"
            ].get(action)
            if target is None:
                self.send_error(400)
                return
            before = list(cart)
            cart[:] = BASKETS[target.removeprefix("cart-")]
            journal.append(
                {
                    "sequence": len(journal) + 1,
                    "actor": "replay_backend",
                    "route": self.path,
                    "form_body": form,
                    "cart_before": before,
                    "cart_after": list(cart),
                }
            )
            self.send_response(303)
            self.send_header("X-WebHelix-Cart-Event", str(len(journal)))
            self.send_header("Location", "/cart")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", cart, journal
        finally:
            server.shutdown()
            worker.join()
