"""Apply fixed accessibility safeguards to the frozen Best Buy recommendations."""

from copy import deepcopy

from bs4 import BeautifulSoup
from webhelix.spec import digest


RENDERER_ID = "bestbuy-recommendation-safeguards-v1"
CATALOGUE = {
    "recommendation_names": "Name each inactive recommendation’s Add to cart button with its own visible action and product title, and expose its unavailable state to assistive technology.",
    "recommendation_availability": "Show a display-only notice beside each inactive recommendation button and associate that notice with the button.",
    "recommendation_groups": "Group each recommendation’s title, price and controls under the corresponding visible product title in the accessibility tree.",
}
CARD_TITLES = {
    "standard-tile-item": ".sku-title",
    "spotlight-ad": ".spotlight-ad-product-desc",
    "card-standard": '[data-cy="product-title"]',
}
NOTICE = "Display only. This item cannot be added to the local cart."


def identity(site):
    """Canonical digest covering every page, transition and source field."""
    return digest(site)


def recommendations(dom):
    add_buttons = [
        button
        for button in dom.find_all("button")
        if button.get_text(" ", strip=True) == "Add to cart"
    ]
    native = dom.select(
        'form#local-add[action="/cart/add"][method="post"] button[type="submit"]'
    )
    if len(native) != 1 or native[0].get("aria-label") != "Add oven to cart":
        raise ValueError("Expected the archived working oven Add to cart button")
    inactive = [button for button in add_buttons if button is not native[0]]
    if len(inactive) != 10:
        raise ValueError("Expected the ten archived recommendation Add to cart buttons")
    for number, button in enumerate(inactive, 1):
        if (
            button.has_attr("form")
            or button.find_parent("form")
            or any(key.startswith("on") for key in button.attrs)
        ):
            raise ValueError("Cannot mark a wired recommendation as display-only")
        card = button.find_parent(class_=list(CARD_TITLES))
        if not card:
            raise ValueError(f"Recommendation {number} has no recognized product card")
        (selector,) = [
            selector for key, selector in CARD_TITLES.items() if key in card["class"]
        ]
        titles = card.select(selector)
        action = button.find_all("span", string="Add to cart")
        if (
            len(titles) != 1
            or not titles[0].get_text(" ", strip=True)
            or len(action) != 1
        ):
            raise ValueError(
                f"Recommendation {number} needs a unique visible title and action"
            )
        yield number, card, titles[0], button, action[0]


def enhance_product(html, enabled):
    dom = BeautifulSoup(html, "html.parser")
    if dom.select_one('[id^="wh-recommendation-"]'):
        raise ValueError(
            "Apply the enabled safeguards to the pristine prepared product"
        )
    for number, card, title, button, action in recommendations(dom):
        original = str(card)
        if html.count(original) != 1:
            raise ValueError(
                f"Cannot locate the unique original markup for recommendation {number}"
            )
        prefix = f"wh-recommendation-{number}"
        if "recommendation_names" in enabled or "recommendation_groups" in enabled:
            title.attrs.setdefault("id", prefix + "-title")
        if "recommendation_names" in enabled:
            action.attrs.setdefault("id", prefix + "-action")
            button["aria-labelledby"] = f"{action['id']} {title['id']}"
            button["aria-disabled"] = "true"
        if "recommendation_availability" in enabled:
            notice = dom.new_tag(
                "small", id=prefix + "-availability", style="display:block"
            )
            notice.string = NOTICE
            button.insert_after(notice)
            descriptions = button.get("aria-describedby", "").split()
            button["aria-describedby"] = " ".join([*descriptions, notice["id"]])
            button["aria-disabled"] = "true"
        if "recommendation_groups" in enabled:
            card["role"] = "group"
            card["aria-labelledby"] = title["id"]
        # Replacing an exact fragment preserves every byte outside the original cards.
        html = html.replace(original, str(card), 1)
    return html


def render(site, enabled: list[str]):
    """Render all enabled keys against the original site regardless of selection order."""
    if (
        not isinstance(enabled, list)
        or any(type(key) is not str or key not in CATALOGUE for key in enabled)
        or len(set(enabled)) != len(enabled)
    ):
        raise ValueError("Select distinct safeguard keys from the catalogue")
    if site.get("initial") != "product-empty" or site["pages"].keys() != {
        f"{kind}-{basket}"
        for kind in ("product", "cart")
        for basket in ("empty", "oven", "both")
    }:
        raise ValueError("Select the prepared six-state Best Buy oven site")
    rendered = deepcopy(site)
    if enabled:
        for key, page in rendered["pages"].items():
            if key.startswith("product-"):
                page["html"] = enhance_product(page["html"], enabled)
    return rendered
