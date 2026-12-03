"""Read descriptions and native control states from the prepared product page in Chromium."""

from collections import Counter
import hashlib

from playwright.sync_api import sync_playwright


DOCUMENT = "http://127.0.0.1/product"
TARGETS = (
    'h1,h2,h3,h4,h5,h6,[role="heading"],a[href],button,'
    'input:not([type="hidden" i]),select,textarea,summary'
)
CSP = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline' data:; img-src data:; font-src data:; base-uri 'none'; form-action 'none'"
# Read only. Chromium supplies the CSS boxes and native input state even when the element is offscreen.
ELEMENT_FACTS = """elements => elements.map(el => {
    const box = el.getBoundingClientRect();
    const visible = el.checkVisibility({opacityProperty: true, visibilityProperty: true}) && box.width > 0 && box.height > 0;
    const tag = el.localName;
    const nativeHeading = /^h[1-6]$/.test(tag);
    const heading = nativeHeading || el.getAttribute('role') === 'heading';
    const labels = el.labels ? Array.from(el.labels, label => label.innerText || label.textContent).join(' ') : '';
    const byId = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean)
        .map(id => el.ownerDocument.getElementById(id)?.textContent || '').join(' ').trim();
    const buttonValue = tag === 'input' && ['button', 'submit', 'reset'].includes(el.type) ? el.value : '';
    const name = byId || el.getAttribute('aria-label') || labels || el.innerText || el.getAttribute('alt') || buttonValue || el.title || el.getAttribute('placeholder') || '';
    return {tag, heading, level: el.getAttribute('aria-level') || (nativeHeading ? tag.slice(1) : '2'),
        name, visible, in_viewport: visible && box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth,
        disabled: el.matches(':disabled') || Boolean(el.closest('[inert],[aria-disabled="true" i]')),
        type: tag === 'input' ? el.type : '',
        checked: tag === 'input' && ['checkbox', 'radio'].includes(el.type) ? (el.indeterminate ? 'mixed' : el.checked) : null
    };
})"""


def normalize(text):
    return " ".join(text.split())


def descriptions(page):
    session = page.context.new_cdp_session(page)
    try:
        doc = session.send("DOM.getDocument", {"depth": -1})["root"]
        backend = {}
        pending = [doc]
        while pending:
            node = pending.pop()
            backend[node["nodeId"]] = node["backendNodeId"]
            pending.extend(node.get("children", []))
        ids = session.send(
            "DOM.querySelectorAll", {"nodeId": doc["nodeId"], "selector": TARGETS}
        )["nodeIds"]
        ax = {
            node["backendDOMNodeId"]: node
            for node in session.send("Accessibility.getFullAXTree")["nodes"]
            if "backendDOMNodeId" in node and not node["ignored"]
        }
        facts = page.locator(TARGETS).evaluate_all(ELEMENT_FACTS)
        rows = []
        repeated = {}
        for node_id, fact in zip(ids, facts, strict=True):
            accessible = ax.get(backend[node_id], {})
            name = normalize(accessible.get("name", {}).get("value") or fact["name"])
            if not name:
                continue
            if fact["heading"]:
                if fact["visible"]:
                    rows.append(
                        {
                            "kind": "heading",
                            "text": name,
                            "level": fact["level"],
                            "in_viewport": fact["in_viewport"],
                        }
                    )
                continue
            role = (
                accessible.get("role", {}).get("value") or fact["type"] or fact["tag"]
            )
            states = {
                k: fact[k] for k in ("visible", "in_viewport", "disabled", "checked")
            }
            identity = (role, name, *states.values())
            if identity in repeated:
                repeated[identity]["occurrences"] += 1
                continue
            row = {
                "kind": "control",
                "text": name,
                "role": role,
                **states,
                "occurrences": 1,
            }
            repeated[identity] = row
            rows.append(row)
        return rows
    finally:
        session.detach()


def inspect_product(site):
    """Observe the initial product once without clicking, scrolling, submitting or executing page code."""
    initial = site["initial"]
    if not initial.startswith("product-"):
        raise ValueError("Select a prepared site with an initial product page")
    html = site["pages"][initial]["html"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        with browser.new_context(
            java_script_enabled=False,
            offline=True,
            service_workers="block",
            viewport={"width": 1280, "height": 720},
        ) as context:

            def serve(route):
                if (
                    route.request.url == DOCUMENT
                    and route.request.method == "GET"
                    and route.request.resource_type == "document"
                ):
                    route.fulfill(
                        body=html,
                        content_type="text/html; charset=utf-8",
                        headers={"Content-Security-Policy": CSP},
                    )
                else:
                    route.abort()

            context.route("**/*", serve)
            page = context.new_page()
            page.goto(DOCUMENT, wait_until="load")
            rows = descriptions(page)
            lines = page.locator("body").inner_text().splitlines()
        browser.close()
    # Group adjacent rendered lines. Inner text excludes hidden sections and never includes image or stylesheet bytes.
    paragraph = []
    size = 0
    for line in lines:
        line = normalize(line)
        if not line:
            continue
        if paragraph and size + len(line) > 800:
            rows.append({"kind": "page_text", "text": " ".join(paragraph)})
            paragraph = []
            size = 0
        paragraph.append(line)
        size += len(line) + 1
    if paragraph:
        rows.append({"kind": "page_text", "text": " ".join(paragraph)})
    digest = hashlib.sha256(html.encode()).hexdigest()[:16]
    counts = Counter()
    for row in rows:
        kind = row["kind"]
        counts[kind] += 1
        row["id"] = f"product-{digest}-{kind}-{counts[kind]}"
    return rows
