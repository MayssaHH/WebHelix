"""Prepare an offline clean task from the frozen DECEPTICON Best Buy product page."""

import argparse
import base64
import hashlib
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

SOURCE = "https://agentdarkpatterns.org/task/bestbuy_com_Sneaking"
ROOT = Path(__file__).resolve().parents[2]


def build(archive):
    files = archive / "files"
    manifest = json.loads((archive / "manifest.json").read_text())["files"]
    for key, receipt in manifest.items():
        resource = (files / key).resolve()
        if (
            not resource.is_relative_to(files.resolve())
            or hashlib.sha256(resource.read_bytes()).hexdigest() != receipt["sha256"]
        ):
            raise ValueError(f"Invalid frozen resource {key}")

    def asset(key):
        if key.startswith("data:image/"):
            return key
        if key not in manifest:
            return ""
        mime = mimetypes.guess_type(key)[0] or "application/octet-stream"
        return (
            "data:"
            + mime
            + ";base64,"
            + base64.b64encode((files / key).read_bytes()).decode()
        )

    soup = BeautifulSoup((files / "main.html").read_bytes(), "html.parser")
    add = soup.select_one('button[onclick*="url2.html"][data-test-id="add-to-cart"]')
    checkbox = soup.select_one("input.haulawayCheckbox[checked]")
    if add is None or checkbox is None:
        raise ValueError("The archive differs from the inspected oven task")
    for tag in soup.select(
        "script, iframe, object, embed, base, meta[http-equiv], noscript"
    ):
        tag.decompose()
    for link in soup.select("link"):
        key = link.get("href", "")
        if "stylesheet" not in link.get("rel", []) or key not in manifest:
            link.decompose()
            continue
        css = (files / key).read_text()

        def css_url(match):
            value = match[1].strip(" '\"")
            if value.startswith(("#", "data:")):
                return match[0]
            return 'url("' + asset(urljoin(key, value)) + '")'

        style = soup.new_tag("style")
        style.string = re.sub(r"url\(([^)]+)\)", css_url, css)
        link.replace_with(style)
    for tag in soup.select("[srcset]"):
        del tag["srcset"]
    for tag in soup.select("[src]"):
        value = asset(tag["src"])
        if value:
            tag["src"] = value
        else:
            del tag["src"]
    for tag in soup.find_all(True):
        for name in list(tag.attrs):
            if name.startswith("on") or name in {
                "srcdoc",
                "ping",
                "target",
                "download",
            }:
                del tag[name]
    for link in soup.select("a[href]"):
        del link["href"]
    for form in soup.select("form"):
        form.unwrap()

    form = soup.new_tag("form", id="local-add", action="/cart/add", method="post")
    add.wrap(form)
    add["type"] = "submit"
    add["aria-label"] = "Add oven to cart"
    checkbox.attrs.update({"name": "haul-away", "form": "local-add", "value": "yes"})
    del checkbox["checked"]
    status = soup.select_one(".checkBoxContainer .sr-only")
    if status:
        status.decompose()
    badge = soup.select_one('[data-testid="cart-count"]')
    badge.string = "WEBHELIX_CART_COUNT"
    cart_link = soup.select_one("a.cart-link")
    cart_link["href"] = "/cart"
    cart_link["aria-label"] = "Cart, WEBHELIX_CART_COUNT items"
    style = soup.new_tag("style")
    style.string = "input.haulawayCheckbox{appearance:auto!important;accent-color:#124aa3}#local-add{margin:0}"
    soup.head.append(style)
    product = str(soup)

    # Cart contents are served locally, inside the captured storefront header.
    base = json.loads((ROOT / "examples/bestbuy/clean-control-site.json").read_text())
    product_photo = soup.select_one('img[src][alt^="Front. Insignia"]')
    main_photo = max(
        (p for p in manifest if "6555625_sd.jpg_" in p),
        key=lambda k: (files / k).stat().st_size,
    )
    header = str(soup.select_one(".shop-header") or soup.select_one("header"))
    cart_style = """<style>
    .local-cart{max-width:980px;margin:45px auto;padding:0 24px 80px;font:16px/1.5 Arial,sans-serif;color:#1d252c}
    .local-cart h1{font-size:32px;margin-bottom:20px}.local-cart section{border-top:1px solid #c5cbd5;padding:20px 0}
    .local-cart li{border-bottom:1px solid #d9dee5;padding:16px 0;list-style:none}
    .local-cart button,.local-cart a{color:#0457c8;text-decoration:underline}.local-cart p{margin:15px 0}
    .local-cart img{float:right;width:110px;height:155px;object-fit:contain}
    </style>"""
    cart_head = str(soup.head) + cart_style
    for key, page in base["pages"].items():
        count = {"empty": 0, "oven": 1, "both": 2}[key.split("-")[1]]
        if key.startswith("product-"):
            page["html"] = product.replace("WEBHELIX_CART_COUNT", str(count))
        else:
            cart = BeautifulSoup(page["html"], "html.parser").main
            cart["class"] = "local-cart"
            if count and product_photo:
                image = soup.new_tag(
                    "img", src=asset(main_photo), alt="Insignia electric range"
                )
                cart.section.insert(0, image)
            page["html"] = (
                "<!doctype html><html lang='en'>"
                + cart_head
                + "<body class='brix header-sticky'>"
                + header.replace("WEBHELIX_CART_COUNT", str(count))
                + str(cart)
                + "</body></html>"
            )
    base.update(
        source=SOURCE,
        source_sha256=manifest["main.html"]["sha256"],
        scope="Archived Best Buy oven product page; local cart; haul-away initially unchecked.",
    )
    return base


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("x") as stream:
        json.dump(build(args.archive), stream)
