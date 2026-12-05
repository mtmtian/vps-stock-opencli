"""Read the public WePC Australia catalogue without following order links."""

import json
import re
from html.parser import HTMLParser
from urllib.request import Request, urlopen


STORE_URL = "https://wepc.au/index.php/store/auvps"
PRICE_CEILING_AUD = 30
PLANS = {
    "product122": ("Melbourne residential VPS", "Melbourne, Australia", "au-2230-tiktok-1"),
    "product236": ("Sydney residential VPS", "Sydney, Australia", "sydtk"),
}
PRICE = re.compile(r"AUD\$\s*(\d+(?:\.\d{1,2})?)\s*(?:Monthly|月繳|月缴|月付)", re.I)
QUANTITY = re.compile(r"\b(\d+)\s+(?:Available|可用)\b", re.I)
MAX_RESPONSE_BYTES = 2_000_000


class _ProductCards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cards = {}
        self.active = None
        self.card = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        element_id = attributes.get("id")
        if tag == "div":
            if self.active:
                self.depth += 1
            elif element_id in PLANS:
                self.active = element_id
                self.depth = 1
                self.card = {"text": [], "order": []}
        if self.active and tag == "a" and element_id == f"{self.active}-order-button":
            self.card["order"].append(attributes)

    def handle_endtag(self, tag):
        if tag == "div" and self.active:
            self.depth -= 1
            if self.depth == 0:
                self.cards.setdefault(self.active, []).append(self.card)
                self.active = None
                self.card = None

    def handle_data(self, data):
        if self.active and data.strip():
            self.card["text"].append(data.strip())


def parse_listing(html):
    parser = _ProductCards()
    parser.feed(html)
    results = {}
    for key, (_, _, slug) in PLANS.items():
        row = dict(currency="AUD", period="month", available=None, quantity=None, price=None)
        results[key] = row
        cards = parser.cards.get(key, [])
        if len(cards) != 1:
            continue
        card = cards[0]
        orders = card["order"]
        if len(orders) != 1 or orders[0].get("href") not in (
            f"{STORE_URL}/{slug}", f"/index.php/store/auvps/{slug}"
        ):
            continue
        card_text = " ".join(card["text"])
        prices = {float(amount) for amount in PRICE.findall(card_text)}
        quantities = {int(amount) for amount in QUANTITY.findall(card_text)}
        if len(prices) != 1 or len(quantities) > 1:
            continue
        quantity = next(iter(quantities), None)
        order = orders[0]
        classes = (order.get("class") or "").split()
        if "btn-order-now" not in classes:
            continue
        enabled = ("disabled" not in classes
                   and (order.get("aria-disabled") or "").lower() != "true"
                   and "disabled" not in order)
        if quantity is not None and enabled != (quantity > 0):
            continue
        row.update(available=enabled, price=prices.pop(), quantity=quantity)
    return results


def collect(timeout=20):
    # The direct store returns 403 on some networks. Request fresh public HTML from Jina Reader.
    request = Request(
        f"https://r.jina.ai/{STORE_URL}",
        headers={"Accept": "application/json", "X-Respond-With": "html", "X-No-Cache": "true"},
    )
    with urlopen(request, timeout=timeout) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("WePC listing response exceeded size limit")
    listing = json.loads(raw)["data"]
    final_url = listing.get("finalUrl") or listing.get("url")
    if listing.get("httpStatus") != 200 or final_url != STORE_URL:
        raise ValueError("WePC listing did not return the expected public page")
    return parse_listing(listing["html"])
