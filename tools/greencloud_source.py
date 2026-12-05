"""Read-only inventory reader for GreenCloud Tokyo IIJ EPYC offers."""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.request import Request, urlopen


STORE_URL = "https://greencloudvps.com/billing/index.php/store/premium-kvm-sale"
PRODUCTS = {
    "1499": "EPYCJP-1",
    "1497": "EPYCJP-2",
    "1501": "EPYCJP-3",
}
PRICE_CEILING_USD_YEAR = 80.0
MAX_RESPONSE_BYTES = 2_000_000
_CARD_RE = re.compile(
    r'<div class="product clearfix" id="product(?P<id>\d+)">(?P<body>.*?)(?=<div class="product clearfix" id="product\d+">|\Z)',
    re.DOTALL,
)
_PRICE_RE = re.compile(r"\$\s*(\d+(?:\.\d{1,2})?)\s*USD\s*Annually", re.IGNORECASE)


def _empty(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "region": "Tokyo, JP",
        "available": None,
        "quantity": None,
        "price": None,
        "currency": "USD",
        "period": "year",
        "url": STORE_URL,
    }


def parse_listing(html: str) -> dict[str, dict[str, Any]]:
    """Parse only the three IIJ product cards by their official product IDs."""
    results = {key: _empty(name) for key, name in PRODUCTS.items()}
    cards = {match.group("id"): match.group("body") for match in _CARD_RE.finditer(html)}
    for product_id, name in PRODUCTS.items():
        body = cards.get(product_id)
        if body is None:
            continue
        name_match = re.search(r'<span id="product\d+-name">([^<]+)</span>', body)
        count_match = re.search(r"(\d+)\s+Available", body, re.IGNORECASE)
        visible_text = unescape(re.sub(r"<[^>]+>", " ", body))
        price_match = _PRICE_RE.search(visible_text)
        if (
            not name_match
            or name_match.group(1).strip() != name
            or not count_match
            or not price_match
            or not re.search(r"Tokyo,\s*JP\s+IIJ\s+Line\s+Location", visible_text, re.IGNORECASE)
        ):
            continue
        price = float(price_match.group(1))
        quantity = int(count_match.group(1))
        results[product_id].update(
            available=quantity > 0,
            quantity=quantity,
            price=price,
        )
    return results


def collect(timeout: float = 20) -> dict[str, dict[str, Any]]:
    request = Request(
        STORE_URL,
        headers={
            "Accept": "text/html",
            "User-Agent": "vps-stock-opencli/1.0 read-only public inventory check",
        },
        method="GET",
    )
    with urlopen(request, timeout=timeout) as response:
        if response.geturl() != STORE_URL:
            raise ValueError("GreenCloud listing redirected away from the expected public page")
        if response.headers.get_content_type() != "text/html":
            raise ValueError("GreenCloud listing did not return HTML")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("GreenCloud listing response exceeded size limit")
    charset = response.headers.get_content_charset() or "utf-8"
    return parse_listing(raw.decode(charset, errors="strict"))
