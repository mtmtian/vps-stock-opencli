import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import bytevirt_source, vps_stock, wepc_source, zgocloud_source


def wepc_card(product_id, slug, price, quantity="", disabled=""):
    return f"""
        <div id="{product_id}">
            <div>AUD${price} Monthly</div>
            <div>{quantity}</div>
            <a id="{product_id}-order-button" class="btn-order-now {disabled}"
               href="/index.php/store/auvps/{slug}">Order Now</a>
        </div>
    """


def zgo_form(pid, name, price, currency="USD", disabled=""):
    return f"""
        <form><strong>{name}</strong><input name="id" value="{pid}">
        <select><option>${price} {currency} Quarterly</option></select>
        <button {disabled}>Order</button></form>
    """


class CurrentOffersTests(unittest.TestCase):
    def test_bytevirt_premium_uses_exact_sku_route_and_quarterly_price(self):
        products = []
        for key, name, region, region_label, line, tier, subtier, cycle, price in (
            (325, "VPS-1024-KVM-ISP-JP", "JP", "JP", "ISP", "isp", "", "monthly", 10),
            (330, "VPS-1024-KVM-CN2 GIA LA", "US", "US (LA)", "China Optimized", "china", "cn2gia", "monthly", 10),
            (76, "VPS-1024-KVM-Premium-JP", "JP", "JP", "China Optimized", "china", "", "quarterly", 15),
            (84, "VPS-2048-KVM-Premium-JP", "JP", "JP", "China Optimized", "china", "", "quarterly", 25.01),
        ):
            products.append({
                "pid": key, "name": name, "region": region, "region_label": region_label,
                "line": line, "tier": tier, "subtier": subtier, "spec": {"ipv4": "1"},
                "stock": {"available": True, "qty": 1},
                "prices": [{"cycle": cycle, "amount": price, "display": f"${price:.2f} USD"}],
            })
        with patch.object(vps_stock, "fetch", return_value=(200, json.dumps({"public_vps": products}))):
            rows = bytevirt_source.collect()
        self.assertEqual((rows["76"]["available"], rows["76"]["period"]), (True, "quarter"))
        self.assertEqual((rows["84"]["available"], rows["84"]["price"]), (False, 25.01))

    def test_wepc_rejects_duplicate_cards_and_conflicting_inventory(self):
        melbourne = wepc_card("product122", "au-2230-tiktok-1", "19.90")
        sydney = wepc_card("product236", "sydtk", "19.90", "1 Available", "disabled")
        rows = wepc_source.parse_listing(melbourne + melbourne + sydney)
        self.assertIsNone(rows["product122"]["available"])
        self.assertIsNone(rows["product236"]["available"])
        row = wepc_source.parse_listing(melbourne)["product122"]
        self.assertTrue(row["available"])
        self.assertIsNone(row["quantity"])

    def test_zgocloud_requires_exact_product_and_usd(self):
        html = zgo_form(126, "Starter", 20) + zgo_form(128, "Standard", 38, "CAD")
        rows = zgocloud_source.parse_listing(200, html)
        self.assertIsNone(rows["127"]["available"])
        self.assertIsNone(rows["128"]["available"])

    def test_cli_baselines_fixed_offers_then_reports_only_eligible_restocks(self):
        first = wepc_card("product122", "au-2230-tiktok-1", "30.01")
        second = wepc_card("product122", "au-2230-tiktok-1", "30.00")
        sydney = wepc_card("product236", "sydtk", "19.90", "0 Available", "disabled")
        starter = zgo_form(127, "Starter", 20, disabled="disabled")
        standard = zgo_form(128, "Standard", 38)
        existing = {"bytevirt-325": {"status": "out_of_stock"}}
        premium = {"76": {"available": True, "price": 15, "quantity": 1, "period": "quarter"}}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            state.write_text(json.dumps(existing), encoding="utf-8")
            histories = []
            with (
                patch.object(bytevirt_source, "collect", return_value=premium),
                patch.object(vps_stock.greencloud_source, "collect", return_value={
                    pid: {"available": False, "quantity": 0, "price": price, "period": "year"}
                    for pid, price in (("1499", 25), ("1497", 35))
                }),
                patch.object(vps_stock.yinnet_source, "collect", return_value={}),
                patch.object(wepc_source, "collect", side_effect=[
                    wepc_source.parse_listing(first + sydney),
                    wepc_source.parse_listing(second + sydney),
                ]),
                patch.object(vps_stock, "fetch", side_effect=[
                    (200, starter + standard),
                    (200, zgo_form(127, "Starter", 20) + standard),
                ]),
            ):
                for _ in range(2):
                    stdout = io.StringIO()
                    with redirect_stdout(stdout):
                        self.assertEqual(vps_stock.main(["--state-file", str(state), "--full"]), 0)
                    histories.append(json.loads(stdout.getvalue()))
        self.assertEqual(histories[0]["transitions"], [])
        self.assertEqual(histories[0]["exceptions"], [])
        events = {row["id"]: row["plans"][0]["price"] for row in histories[1]["transitions"]}
        self.assertEqual(set(events), {"wepc-au-2230-tiktok-1", "zgocloud-tokyo-127"})
        self.assertEqual((events["wepc-au-2230-tiktok-1"]["currency"], events["wepc-au-2230-tiktok-1"]["amount"]), ("AUD", 30))
        self.assertEqual(events["zgocloud-tokyo-127"]["period"], "quarter")
