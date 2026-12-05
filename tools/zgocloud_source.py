"""Watch two China-optimized Tokyo plans from ZgoCloud's public catalogue."""

if __package__:
    from .bytevirt_source import _load_stock_parser
else:
    from bytevirt_source import _load_stock_parser


STORE_URL = "https://clients.zgovps.com/index.php?/cart/tokyo-intel-vps/"
REGION = "Tokyo, Japan"
PLANS = {"127": ("Starter", 20), "128": ("Standard", 38)}


def parse_listing(status, html):
    check_offer = _load_stock_parser().check_whmcs_offer_html
    results = {}
    for key, (name, _) in PLANS.items():
        row = dict(currency="USD", period="quarter", available=None, quantity=None, price=None)
        results[key] = row
        parsed = check_offer(
            {
                "id": f"zgocloud-tokyo-{key}",
                "provider": "ZgoCloud",
                "region": REGION,
                "url": STORE_URL,
                "plan_name": name,
                "target_period": "quarter",
                "priority": "value",
                "network": "BGP Network, China Optimised",
            },
            status,
            html,
        )
        if len(parsed["plans"]) == 1:
            plan = parsed["plans"][0]
            if plan["product_id"] == int(key) and plan["price"]["currency"] == "USD":
                row.update(available=plan["available"], price=plan["price"]["amount"])
    return results


def collect(timeout=15):
    return parse_listing(*_load_stock_parser().fetch(STORE_URL, timeout=timeout))
