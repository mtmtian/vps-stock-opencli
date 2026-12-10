import json
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import vps_stock  # noqa: E402
from vps_stock import yinnet_source  # noqa: E402

from vps_stock import (  # noqa: E402
    check_bwh_json,
    check_bytevirt_json,
    check_colocrossing_markdown,
    check_counted_html,
    check_dedione_html,
    check_exa_discovery,
    check_frantech_html,
    check_html,
    check_novixlink_markdown,
    check_zorocloud_html,
    check_yt_net_markdown,
    check_reddit,
    check_provider,
    check_twitter_discovery,
    check_twitter,
    check_whmcs_offer_html,
    dedupe_discovery_results,
    find_transitions,
    filter_discovery_posts,
    _parse_twitter_posts,
    main,
    monitorability,
    prune_state_posts,
    select_non_social_providers,
    select_providers,
    select_sources,
)


class VpsStockParsingTests(unittest.TestCase):
    def _bytevirt_provider(self, product_id=325):
        return next(
            provider for provider in vps_stock.PROVIDERS
            if provider.get("product_id") == product_id
        )

    def _bytevirt_catalog(
        self,
        product_id=325,
        price=10,
        cycle="monthly",
        available=False,
        display=None,
        currency=None,
    ):
        provider = self._bytevirt_provider(product_id)
        price_record = {
            "cycle": cycle,
            "amount": price,
            "display": display or "$%.2f USD" % price,
        }
        if currency is not None:
            price_record["currency"] = currency
        product = {
            "pid": product_id,
            "name": provider["plan_name"],
            "region": provider["target_region"],
            "line": provider["target_line"],
            "tier": provider["target_tier"],
            "subtier": provider["target_subtier"],
            "stock": {"available": available, "qty": 1 if available else 0},
            "spec": {"vcpu": 1, "ram": "1 GB", "ipv4": "1", "virt": "KVM"},
            "prices": [price_record],
        }
        return json.dumps({"public_vps": [product]})

    def test_bytevirt_requires_matching_sku_monthly_price_and_dedicated_ipv4(self):
        provider = self._bytevirt_provider()
        unavailable = check_bytevirt_json(provider, 200, self._bytevirt_catalog())
        self.assertEqual(unavailable["status"], "out_of_stock")
        self.assertEqual(unavailable["plans"][0]["price"]["amount"], 10)

        available = check_bytevirt_json(
            provider, 200, self._bytevirt_catalog(available=True)
        )
        self.assertEqual(available["status"], "available")
        self.assertEqual(available["plans"][0]["spec"]["ipv4"], "1")

        cad_price = check_bytevirt_json(
            provider, 200, self._bytevirt_catalog(display="$10.00 CAD")
        )
        self.assertEqual(cad_price["status"], "offer_changed")
        self.assertEqual(cad_price["plans"][0]["price"]["currency"], "CAD")
        self.assertEqual(
            check_bytevirt_json(
                provider,
                200,
                self._bytevirt_catalog(display="€10.00 CAD"),
            )["status"],
            "unknown",
        )
        self.assertEqual(
            check_bytevirt_json(
                provider,
                200,
                self._bytevirt_catalog(currency="CAD"),
            )["status"],
            "unknown",
        )
        self.assertEqual(
            check_bytevirt_json(
                provider,
                200,
                self._bytevirt_catalog(display="$11.00 USD"),
            )["status"],
            "unknown",
        )

        self.assertEqual(
            check_bytevirt_json(
                provider, 200, self._bytevirt_catalog(cycle="annually")
            )["status"],
            "offer_changed",
        )
        self.assertEqual(
            check_bytevirt_json(
                provider, 200, self._bytevirt_catalog(price=16, available=True)
            )["status"],
            "offer_changed",
        )

        for catalog in (
            self._bytevirt_catalog(display=None).replace('"display": "$10.00 USD"', '"display": null'),
            self._bytevirt_catalog().replace('"ipv4": "1"', '"ipv4": "NAT shared"'),
            self._bytevirt_catalog().replace('"region": "JP"', '"region": "US"'),
            "{bad json",
        ):
            with self.subTest(catalog=catalog[:40]):
                result = check_bytevirt_json(provider, 200, catalog)
                self.assertNotEqual(result["status"], "available")

    def test_bytevirt_offer_changed_state_preserves_then_restores_restock_detection(self):
        provider = self._bytevirt_provider(330)
        available = check_bytevirt_json(
            provider,
            200,
            self._bytevirt_catalog(330, price=12, available=True),
        )
        changed_price = check_bytevirt_json(
            provider,
            200,
            self._bytevirt_catalog(330, price=16, available=True),
        )
        missing_monthly = check_bytevirt_json(
            provider,
            200,
            self._bytevirt_catalog(330, cycle="annually", price=100),
        )
        malformed_price = check_bytevirt_json(
            provider,
            200,
            self._bytevirt_catalog(330, display="$12.00 CAD"),
        )

        self.assertEqual(changed_price["status"], "offer_changed")
        self.assertEqual(missing_monthly["status"], "offer_changed")
        self.assertEqual(malformed_price["status"], "unknown")

        state = vps_stock.merge_state({}, [available])
        self.assertEqual(find_transitions([changed_price], state), [])
        state = vps_stock.merge_state(state, [changed_price])
        self.assertEqual(state[provider["id"]]["status"], "offer_changed")

        state_after_schema_error = vps_stock.merge_state(state, [malformed_price])
        self.assertEqual(state_after_schema_error[provider["id"]]["status"], "offer_changed")
        self.assertEqual(
            state_after_schema_error[provider["id"]]["last_attempt"]["status"],
            "unknown",
        )
        self.assertEqual(find_transitions([available], state_after_schema_error), [available])

    def test_bytevirt_only_cli_preserves_offer_change_and_detects_recovery(self):
        def catalog(price, available):
            return {
                str(product_id): {
                    "name": "VPS target %s" % product_id,
                    "available": available,
                    "price": price,
                    "quantity": 1 if available else 0,
                    "region": "Japan" if product_id == 325 else "Los Angeles, US",
                    "url": "https://bytevirt.com/index.php?m=bvstore",
                }
                for product_id in (325, 330)
            }

        outputs = []
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            for payload in (
                catalog(12, True),
                catalog(16, False),
                {"325": {"name": "Japan target", "available": None, "region": "Japan", "url": "https://bytevirt.com/index.php?m=bvstore"}, "330": {"name": "LA target", "available": None, "region": "Los Angeles, US", "url": "https://bytevirt.com/index.php?m=bvstore"}},
                catalog(12, True),
            ):
                output = io.StringIO()
                with patch("vps_stock.bytevirt_source.collect", return_value=payload), patch("sys.stdout", output):
                    self.assertEqual(
                        main(
                            [
                                "--bytevirt-only",
                                "--full",
                                "--state-file",
                                str(state_file),
                            ]
                        ),
                        0,
                    )
                outputs.append(json.loads(output.getvalue()))

        self.assertEqual(outputs[0]["transitions"], [])
        self.assertEqual(
            {item["status"] for item in outputs[1]["items"]}, {"ineligible"}
        )
        self.assertEqual({item["status"] for item in outputs[2]["items"]}, {"unknown"})
        self.assertEqual(
            {item["status"] for item in outputs[3]["items"]}, {"available"}
        )
        self.assertEqual(
            {item["id"] for item in outputs[3]["transitions"]},
            {"bytevirt-325", "bytevirt-330"},
        )

    def test_bytevirt_transition_fires_once_after_restock(self):
        provider = self._bytevirt_provider(330)
        out_of_stock = check_bytevirt_json(
            provider, 200, self._bytevirt_catalog(330, price=12)
        )
        available = check_bytevirt_json(
            provider,
            200,
            self._bytevirt_catalog(330, price=12, available=True),
        )
        baseline = {out_of_stock["id"]: out_of_stock}
        self.assertEqual(find_transitions([available], baseline), [available])
        self.assertEqual(find_transitions([available], {available["id"]: available}), [])

    def test_bytevirt_offers_share_one_public_catalog_fetch(self):
        products = [
            json.loads(self._bytevirt_catalog(product_id))["public_vps"][0]
            for product_id in (325, 330)
        ]
        catalog = json.dumps({"public_vps": products})
        cache = {}
        with patch("vps_stock._fetch_official", return_value=(200, catalog)) as fetch:
            results = [
                check_provider(self._bytevirt_provider(product_id), fetch_cache=cache)
                for product_id in (325, 330)
            ]
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual([result["status"] for result in results], ["out_of_stock", "out_of_stock"])

    def test_bytevirt_selection_and_monitorability_are_scoped(self):
        providers = [
            item for item in vps_stock.PROVIDERS if item.get("kind") == "bytevirt_json"
        ]
        self.assertEqual({provider["product_id"] for provider in providers}, {325, 330})
        rows = {item["id"]: item for item in monitorability(bytevirt_only=True, legacy=True)}
        self.assertEqual(set(rows), {provider["id"] for provider in providers})
        self.assertTrue(all(row["level"] == "stock" for row in rows.values()))

    def test_bytevirt_only_cli_limits_monitorability_output(self):
        output = io.StringIO()
        with patch("sys.stdout", output):
            self.assertEqual(main(["--bytevirt-only", "--monitorability"]), 0)
        ids = {item["id"] for item in json.loads(output.getvalue())["items"]}
        self.assertEqual(
            ids,
            {
                "bytevirt-jp-isp-series", "bytevirt-la-cn2-gia-series",
                "bytevirt-la-329-annual", "bytevirt-jp-324-prepaid",
                "bytevirt-76-quarter", "bytevirt-84-quarter",
            },
        )

    def test_default_state_path_uses_standalone_project_namespace(self):
        with patch("vps_stock.Path.home", return_value=Path("/tmp/test-home")):
            self.assertEqual(
                vps_stock._state_path(None),
                Path("/tmp/test-home/.cache/vps-stock-opencli/vps-stock-targets.json"),
            )
            self.assertEqual(
                vps_stock._state_path(None, legacy=True),
                Path("/tmp/test-home/.cache/vps-stock-opencli/vps-stock.json"),
            )
            self.assertEqual(
                vps_stock._state_path("~/custom.json"), Path("~/custom.json").expanduser()
            )

    def test_default_monitorability_shows_current_targets_and_legacy_is_explicit(self):
        rows = {item["id"]: item for item in monitorability()}
        self.assertEqual(
            set(rows),
            {
                "bytevirt-jp-isp-series",
                "greencloud-tokyo-iij-epycjp-1",
                "greencloud-tokyo-iij-epycjp-2",
                "greencloud-tokyo-premium-mini",
                "bytevirt-la-cn2-gia-series",
                "bytevirt-la-329-annual",
                "bytevirt-jp-324-prepaid",
                "bytevirt-76-quarter",
                "bytevirt-84-quarter",
                yinnet_source.SOURCE_KEY,
                "wepc-au-2230-tiktok-1",
                "wepc-sydtk",
                "zgocloud-tokyo-127",
                "zgocloud-tokyo-128",
            },
        )
        self.assertIn("buyvm-lv", {item["id"] for item in monitorability(legacy=True)})

    def test_target_mapper_separates_monthly_and_annual_offers(self):
        bytevirt_rows = {
            "329": {
                "name": "VPS 329 monthly",
                "available": False,
                "price": 14.0,
                "quantity": 0,
                "region": "Los Angeles, US",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            },
            "329-year": {
                "name": "VPS 329 annual",
                "available": False,
                "price": 66.0,
                "quantity": 0,
                "region": "Los Angeles, US",
                "url": "https://bytevirt.com/index.php?m=bvstore",
                "period": "year",
            },
        }
        with patch("vps_stock.bytevirt_source.collect", return_value=bytevirt_rows):
            results = vps_stock.run_target_checks(bytevirt_only=True)
        mapped = {result["id"]: result for result in results}
        self.assertEqual(mapped["bytevirt-329"]["status"], "out_of_stock")
        self.assertEqual(mapped["bytevirt-329-year"]["status"], "out_of_stock")
        self.assertEqual(
            mapped["bytevirt-329"]["plans"][0]["price"]["period"], "month"
        )
        self.assertEqual(
            mapped["bytevirt-329-year"]["plans"][0]["price"]["period"], "year"
        )

    def test_greencloud_products_are_in_default_checks_and_price_gated(self):
        rows = {
            key: {
                "name": name,
                "region": "Tokyo, JP",
                "available": False,
                "quantity": 0,
                "price": {"1499": 25.0, "1497": 35.0}[key],
                "currency": "USD",
                "period": "year",
                "url": "https://greencloudvps.com/billing/index.php/store/premium-kvm-sale",
            }
            for key, name in vps_stock.greencloud_source.PRODUCTS.items()
        }
        with (
            patch("vps_stock.bytevirt_source.collect", return_value={}),
            patch("vps_stock.greencloud_source.collect", return_value=rows) as collect,
        ):
            mapped = {
                result["id"]: result
                for result in vps_stock.run_target_checks(timeout=20)
            }
        collect.assert_called_once()
        self.assertEqual(mapped["greencloud-tokyo-iij-epycjp-1"]["status"], "out_of_stock")
        self.assertEqual(mapped["greencloud-tokyo-iij-epycjp-1"]["plans"][0]["price"]["period"], "year")
        self.assertEqual(
            {row["id"] for row in monitorability()},
            {"bytevirt-jp-isp-series", "bytevirt-la-cn2-gia-series", "bytevirt-la-329-annual", "bytevirt-jp-324-prepaid", "bytevirt-76-quarter", "bytevirt-84-quarter", yinnet_source.SOURCE_KEY, "wepc-au-2230-tiktok-1", "wepc-sydtk", "zgocloud-tokyo-127", "zgocloud-tokyo-128", "greencloud-tokyo-iij-epycjp-1", "greencloud-tokyo-iij-epycjp-2", "greencloud-tokyo-premium-mini"},
        )
        self.assertFalse(any("greencloud-tokyo-iij" in row["id"] for row in monitorability(legacy=True)))

    def test_default_cli_uses_targets_and_unknown_preserves_last_good_state(self):
        old_state = {
            "bytevirt-325": {
                "id": "bytevirt-325",
                "provider": "ByteVirt",
                "status": "available",
                "plans": [{"plan": "previous good offer"}],
            }
        }
        unknown = {
            "325": {
                "name": "VPS-1024-KVM-ISP-JP",
                "available": None,
                "price": None,
                "quantity": None,
                "region": "Japan",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            state_file.write_text(json.dumps(old_state), encoding="utf-8")
            output = io.StringIO()
            with patch("vps_stock.bytevirt_source.collect", return_value=unknown), patch(
                "vps_stock.yinnet_source.collect",
                return_value={yinnet_source.SOURCE_KEY: {"name": "VPS ①", "available": None}},
            ), patch("vps_stock.select_sources") as legacy_sources, patch(
                "vps_stock.wepc_source.collect", return_value={}
            ), patch(
                "vps_stock.zgocloud_source.collect", return_value={}
            ), patch(
                "sys.stdout", output
            ):
                self.assertEqual(main(["--state-file", str(state_file), "--full"]), 0)
            saved = json.loads(state_file.read_text(encoding="utf-8"))

        legacy_sources.assert_not_called()
        self.assertEqual(saved["bytevirt-325"]["status"], "available")
        self.assertEqual(saved["bytevirt-325"]["last_attempt"]["status"], "unknown")
        reported = {item["id"]: item for item in json.loads(output.getvalue())["items"]}
        self.assertEqual(reported["bytevirt-325"]["status"], "unknown")

    def test_default_mapper_rejects_invalid_price_and_quantity_contradictions(self):
        common = {"name": "target", "region": "Japan", "url": "https://example.test"}
        cases = [
            {**common, "available": True, "price": None, "quantity": 1},
            {**common, "available": True, "price": 10.0, "quantity": 0},
            {**common, "available": False, "price": 10.0, "quantity": 1},
            {**common, "available": False, "price": "bad", "quantity": 0},
        ]
        for record in cases:
            with self.subTest(record=record):
                mapped = vps_stock._external_observation("bytevirt", "325", record)
                self.assertEqual(mapped["status"], "unknown")

    def test_new_bytevirt_sku_and_relisting_only_alert_after_catalog_baseline(self):
        def sku(number, status):
            return {"id": f"bytevirt-{number}", "provider": "ByteVirt", "status": status}

        anchor = sku(325, "out_of_stock")
        added = sku(400, "available")
        results = [anchor, added]
        empty = vps_stock.reconcile_bytevirt_catalog({}, results)
        self.assertEqual(find_transitions(results, empty), [])
        prior = {anchor["id"]: anchor}
        baseline = vps_stock.reconcile_bytevirt_catalog(prior, results)
        self.assertEqual(find_transitions(results, baseline), [added])
        saved = vps_stock.merge_state(baseline, results)
        self.assertEqual(find_transitions(results, saved), [])
        self.assertEqual(vps_stock.reconcile_bytevirt_catalog(saved, [sku(325, "unknown")]), saved)
        after_delisting = vps_stock.reconcile_bytevirt_catalog(saved, [anchor])
        self.assertEqual(after_delisting, prior)
        self.assertEqual(find_transitions(results, vps_stock.reconcile_bytevirt_catalog(after_delisting, results)), [added])

    def test_default_ineligible_offers_are_normal_and_restock_can_recover(self):
        bytevirt_rows = {
            "325": {
                "name": "Japan monthly above budget",
                "available": False,
                "price": 16.0,
                "quantity": 0,
                "region": "Japan",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            },
            "330": {
                "name": "LA monthly removed",
                "available": False,
                "price": None,
                "quantity": 0,
                "region": "Los Angeles, US",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            },
            "329-year": {
                "name": "LA annual above budget",
                "available": False,
                "price": 70.0,
                "quantity": 0,
                "region": "Los Angeles, US",
                "url": "https://bytevirt.com/index.php?m=bvstore",
                "period": "year",
            },
        }
        with patch("vps_stock.bytevirt_source.collect", return_value=bytevirt_rows):
            results = vps_stock.run_target_checks(bytevirt_only=True)
        mapped = {item["id"]: item for item in results}
        self.assertEqual(
            {mapped[item]["status"] for item in ("bytevirt-325", "bytevirt-330", "bytevirt-329-year")},
            {"ineligible"},
        )
        old_state = vps_stock.merge_state({}, results)
        recovered = dict(mapped["bytevirt-325"], status="available")
        self.assertEqual(find_transitions([recovered], old_state), [recovered])

    def test_default_cli_does_not_report_expected_ineligible_offers_as_exceptions(self):
        bytevirt_rows = {
            "325": {
                "name": "Japan monthly above budget",
                "available": False,
                "price": 16.0,
                "quantity": 0,
                "region": "Japan",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            },
            "330": {
                "name": "LA monthly removed",
                "available": False,
                "price": None,
                "quantity": 0,
                "region": "Los Angeles, US",
                "url": "https://bytevirt.com/index.php?m=bvstore",
            },
        }
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            with patch("vps_stock.bytevirt_source.collect", return_value=bytevirt_rows), patch(
                "vps_stock.yinnet_source.collect", return_value={}
            ), patch(
                "vps_stock.wepc_source.collect", return_value={}
            ), patch(
                "vps_stock.zgocloud_source.collect", return_value={}
            ), patch(
                "vps_stock.greencloud_source.collect", return_value={}
            ), patch("sys.stdout", output):
                self.assertEqual(
                    main(["--state-file", str(Path(directory) / "state.json"), "--full"]),
                    0,
                )
        report = json.loads(output.getvalue())
        self.assertEqual(report["run_status"], "complete")
        self.assertEqual(report["exceptions"], [])
        self.assertEqual(
            {item["status"] for item in report["items"]}, {"ineligible"}
        )

    def test_zorocloud_tracks_jp_titan_plus_inventory(self):
        provider = {
            "id": "zorocloud-jp-titan-plus-138",
            "provider": "ZoroCloud",
            "region": "Japan",
            "priority": "value",
            "network": "Japan residential dual ISP; provider claim",
            "url": "https://my.zorocloud.com/store/jpisp",
            "plan_name": "JP-Titan-Plus",
            "target_price": 138.0,
            "target_currency": "CNY",
            "target_period": "month",
        }
        html = """
        <div class="package" id="product205">
          <h3 class="package-title">JP-Titan-Plus</h3>
          <div class="price-amount">¥138.00 CNY</div>
          <div class="price-cycle">月缴</div>
          <a class="btn disabled">立即购买</a>
          <div class="package-qty">0 可用</div>
        </div>
        """
        result = check_zorocloud_html(provider, 200, html)
        self.assertEqual(result["status"], "out_of_stock")
        self.assertEqual(result["plans"][0]["plan"], "JP-Titan-Plus")
        self.assertEqual(result["plans"][0]["price"]["amount"], 138.0)
        self.assertFalse(result["plans"][0]["available"])

        available_html = html.replace('class="btn disabled"', 'class="btn"').replace("0 可用", "2 可用")
        available = check_zorocloud_html(provider, 200, available_html)
        self.assertEqual(available["status"], "available")
        self.assertTrue(available["plans"][0]["available"])

        order_only_html = html.replace(
            '<a class="btn disabled">立即购买</a>\n          <div class="package-qty">0 可用</div>',
            '<a class="btn">立即购买</a>',
        )
        order_only = check_zorocloud_html(provider, 200, order_only_html)
        self.assertEqual(order_only["status"], "available")
        self.assertEqual(order_only["confidence"], "medium")
        self.assertIsNone(order_only["plans"][0]["count"])

        missing_price = check_zorocloud_html(
            provider,
            200,
            html.replace('<div class="price-amount">¥138.00 CNY</div>', ""),
        )
        self.assertEqual(missing_price["status"], "unknown")

    def test_yt_net_markdown_tracks_each_lax_plan_independently(self):
        markdown = """
### US.LAX.A
¥22/月
¥28/月
IP IPv4
CPU 1 vCPU
缺货

### US.LAX.B
¥35/月
¥48/月
IP IPv4
CPU 2 vCPU
"""
        plan_a = {
            "id": "yt-net-us-lax-a-22",
            "provider": "YT.NET",
            "region": "Los Angeles, US",
            "priority": "value",
            "network": "China optimization unconfirmed",
            "url": "https://cloud.yt.net/deploy/us-lax",
            "plan_name": "US.LAX.A",
            "target_price": 22.0,
            "target_currency": "CNY",
            "target_period": "month",
        }
        plan_b = {**plan_a, "id": "yt-net-us-lax-b-35", "plan_name": "US.LAX.B", "target_price": 35.0}

        result_a = check_yt_net_markdown(plan_a, 200, markdown)
        result_b = check_yt_net_markdown(plan_b, 200, markdown)

        self.assertEqual(result_a["status"], "out_of_stock")
        self.assertEqual(result_a["plans"][0]["plan"], "US.LAX.A")
        self.assertEqual(result_a["plans"][0]["price"]["amount"], 22.0)
        self.assertEqual(result_a["plans"][0]["price"]["currency"], "CNY")
        self.assertFalse(result_a["plans"][0]["available"])
        self.assertEqual(result_b["status"], "available")
        self.assertEqual(result_b["plans"][0]["plan"], "US.LAX.B")
        self.assertEqual(result_b["plans"][0]["price"]["amount"], 35.0)
        self.assertTrue(result_b["plans"][0]["available"])

        changed = check_yt_net_markdown(
            plan_a,
            200,
            "### US.LAX.A\n¥28/月\n\n### US.LAX.B\n¥48/月\n",
        )
        self.assertEqual(changed["status"], "offer_changed")
        self.assertEqual(changed["observed_prices"], [28.0])

        missing_price = check_yt_net_markdown(
            plan_a,
            200,
            "### US.LAX.A\nIP IPv4\nCPU 1 vCPU\n",
        )
        self.assertEqual(missing_price["status"], "unknown")

    def test_colocrossing_config_page_parses_target_monthly_plan(self):
        provider = {
            "id": "colocrossing-cloud-vps-1gb",
            "provider": "ColoCrossing",
            "region": "Multi-location",
            "priority": "value",
            "network": "route optimization unconfirmed",
            "url": "https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/1gb-ram",
            "plan_name": "Cloud Virtual Private Servers - 1GB RAM",
            "target_price": 3.95,
        }
        markdown = """
# Configure
## Cloud Virtual Private Servers - 1GB RAM
## Choose Billing Cycle
###### Monthly
$3.95 USD
Total Due Today
$3.95 USD
Continue
Add to Cart
"""
        result = check_colocrossing_markdown(provider, 200, markdown)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["confidence"], "medium")
        self.assertEqual(result["plans"][0]["price"]["amount"], 3.95)
        self.assertTrue(result["plans"][0]["price"]["price_eligible"])

    def test_colocrossing_config_page_detects_sold_out_target_plan(self):
        provider = {
            "id": "colocrossing-cloud-vps-2gb",
            "provider": "ColoCrossing",
            "region": "Multi-location",
            "priority": "value",
            "network": "route optimization unconfirmed",
            "url": "https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/2gb-ram",
            "plan_name": "Cloud Virtual Private Servers - 2GB RAM",
            "target_price": 6.95,
        }
        markdown = """
## Cloud Virtual Private Servers - 2GB RAM
###### Monthly
$6.95 USD
Out of Stock
"""
        result = check_colocrossing_markdown(provider, 200, markdown)
        self.assertEqual(result["status"], "out_of_stock")
        self.assertFalse(result["plans"][0]["available"])

    def test_buyvm_cart_parses_per_plan_available_counts(self):
        provider = {
            "id": "buyvm-lv",
            "provider": "BuyVM",
            "region": "Las Vegas, US",
            "priority": "value",
            "network": "standard",
            "url": "https://my.frantech.ca/cart.php?gid=37",
        }
        html = """
        <h3 class="package-name">LV RYZEN KVM 512MB</h3>
        <div class="price"><span>$</span>3.00 USD<span>/mo</span></div>
        <div class="package-qty">0 Available</div>
        <h3 class="package-name">LV RYZEN KVM 1GB</h3>
        <div class="price"><span>$</span>5.00 USD<span>/mo</span></div>
        <div class="package-qty">3 Available</div>
        """
        result = check_frantech_html(provider, 200, html)
        self.assertEqual(result["status"], "available")
        self.assertFalse(result["plans"][0]["available"])
        self.assertTrue(result["plans"][1]["available"])
        self.assertEqual(result["plans"][1]["price"]["amount"], 5.0)
        self.assertEqual(result["plans"][1]["price"]["period"], "month")
        self.assertTrue(result["plans"][1]["price"]["price_eligible"])

    def test_buyvm_sources_cover_all_four_frantech_amd_categories(self):
        sources = {
            item["id"]: item["url"]
            for item in select_providers()
            if item["provider"] == "BuyVM"
        }
        self.assertEqual(
            sources,
            {
                "buyvm-lv": "https://my.frantech.ca/cart.php?gid=37",
                "buyvm-ny": "https://my.frantech.ca/cart.php?gid=38",
                "buyvm-miami": "https://my.frantech.ca/cart.php?gid=48",
                "buyvm-switzerland": "https://my.frantech.ca/cart.php?gid=39",
            },
        )

    def test_counted_html_treats_zero_as_out_of_stock(self):
        provider = {
            "id": "greencloud-us",
            "provider": "GreenCloud",
            "region": "US",
            "priority": "value",
            "network": "standard",
            "url": "https://example.invalid/store",
            "plan_prefixes": ["BudgetKVM"],
        }
        html = "BudgetKVMLA-1 0 Available BudgetKVMLA-2 3 Available"
        result = check_counted_html(provider, 200, html)
        self.assertEqual(result["status"], "available")
        self.assertFalse(result["plans"][0]["available"])
        self.assertTrue(result["plans"][1]["available"])

    def test_greencloud_parser_tracks_exact_iij_products_and_annual_usd_price(self):
        cards = []
        for product_id, name in (("1499", "EPYCJP-1"), ("1497", "EPYCJP-2"), ("1501", "EPYCJP-3")):
            price = {"1499": 25.0, "1497": 35.0, "1501": 68.0}[product_id]
            cards.append(
                f'<div class="product clearfix" id="product{product_id}">'
                f'<header><span id="product{product_id}-name">{name}</span>'
                '<span class="qty">0 Available</span></header>'
                f'<div>${price:.2f} USD Annually Tokyo, JP IIJ Line Location</div></div>'
            )
        cards.append(
            '<div class="product clearfix" id="product1503">'
            '<span id="product1503-name">EPYCJP-1 (Softbank)</span>'
            '<span>3 Available</span><div>$25.00 USD Annually</div></div>'
        )
        parsed = vps_stock.greencloud_source.parse_listing("".join(cards))
        self.assertEqual(set(parsed), {"1499", "1497"})
        self.assertEqual(parsed["1497"]["price"], 35.0)
        self.assertEqual(parsed["1499"]["available"], False)
        self.assertEqual(parsed["1499"]["price"], 25.0)
        self.assertEqual(parsed["1499"]["period"], "year")

        updated_price_html = cards[0].replace("$25.00", "$24.00")
        self.assertEqual(vps_stock.greencloud_source.parse_listing(updated_price_html)["1499"]["price"], 24.0)

    def test_greencloud_mini_requires_exact_monthly_tokyo_card(self):
        source = vps_stock.greencloud_source
        card = ('<div class="product clearfix" id="product123">'
                '<span id="product123-name">CN Premium Optimized Plan Mini (Tokyo)</span>'
                '0 Available CMIN2 $25.00 USD Monthly</div>')
        self.assertEqual(source.parse_mini(card)["quantity"], 0)
        self.assertTrue(source.parse_mini(card.replace("0 Available", "2 Available"))["available"])
        for invalid in (card + card, card.replace("Tokyo", "Singapore"), card.replace("Monthly", "Annually")):
            self.assertIsNone(source.parse_mini(invalid)["available"])

    def test_greencloud_bytevirt_only_returns_before_greencloud_fetch(self):
        with (
            patch("vps_stock.bytevirt_source.collect", return_value={}),
            patch("vps_stock.greencloud_source.collect") as collect,
        ):
            results = vps_stock.run_target_checks(bytevirt_only=True)
        self.assertEqual(results, [])
        collect.assert_not_called()

    def test_counted_html_reports_cloudflare_as_blocked(self):
        provider = {
            "id": "greencloud-us",
            "provider": "GreenCloud",
            "region": "US",
            "priority": "value",
            "network": "standard",
            "url": "https://example.invalid/store",
            "plan_prefixes": ["BudgetKVM"],
        }
        result = check_counted_html(provider, 403, "Just a moment")
        self.assertEqual(result["status"], "blocked")

    def test_novixlink_markdown_parses_cad_usd_prices_and_sold_out_state(self):
        provider = {
            "id": "novixlink-ntt-isp-vps",
            "provider": "NovixLink",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "AS9929 / CMIN2",
            "url": "https://novixlink.com/store/nttispipvps",
        }
        markdown = """
### LAX-CUPN Lite 轻量版

 $6.99 CAD

 ~ $4.89 USD

[立即购买](https://novixlink.com/store/nttispipvps/lax-cupn-lite)

全部售罄

### LAX-CUPN Pro 进阶版

 $15.99 CAD

 ~ $11.19 USD

[立即购买](https://novixlink.com/store/nttispipvps/lax-cupn-pro)
"""
        result = check_novixlink_markdown(provider, 200, markdown)

        self.assertEqual(result["status"], "available")
        self.assertEqual(len(result["plans"]), 2)
        self.assertFalse(result["plans"][0]["available"])
        self.assertTrue(result["plans"][1]["available"])
        self.assertEqual(result["plans"][0]["price"]["currency"], "CAD")
        self.assertEqual(result["plans"][0]["price"]["monthly_equivalent"], 4.89)
        self.assertTrue(result["plans"][1]["price"]["price_eligible"])
        self.assertIn("lax-cupn-lite", result["plans"][0]["product_url"])

    def test_hostdare_store_counts_cover_the_three_cn2_categories(self):
        provider = {
            "id": "hostdare-lax-cn2-hdd",
            "provider": "HostDare",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "CN2",
            "url": "https://bill.hostdare.com/store/premium-china-optimized-kvm-vps",
            "plan_prefixes": ["CKVM"],
        }
        html = "CKVM1 0 Available CKVM5 2 Available CKVM8 0 Available"
        result = check_counted_html(provider, 200, html)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["plans"][1]["count"], 2)

    def test_bwh_json_uses_public_product_and_datacenter_inventory(self):
        provider = {
            "id": "bwh-lax-cn2",
            "provider": "BWH",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "CN2 GIA",
            "url": "https://bandwagonhost.com/order/get-data",
            "tiers": ["ecommerce"],
            "datacenters": ["USCA_6", "USCA_9"],
        }
        payload = {
            "products": [
                {
                    "id": 87,
                    "name": "SPECIAL 20G KVM PROMO V5 - CN2 GIA ECOMMERCE",
                    "outOfStock": False,
                    "tiers": ["ecommerce"],
                    "datacenters": {"USCA_6": 50},
                    "prices": [{"period": "Quarterly", "cents": 4999}],
                },
                {
                    "id": 88,
                    "name": "Sold out CN2 plan",
                    "outOfStock": True,
                    "tiers": ["ecommerce"],
                    "datacenters": {"USCA_9": 55},
                    "prices": [{"period": "Quarterly", "cents": 8999}],
                },
            ]
        }
        result = check_bwh_json(provider, 200, json.dumps(payload))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["plans"][0]["product_id"], 87)
        self.assertTrue(result["plans"][0]["available"])
        self.assertFalse(result["plans"][1]["available"])
        self.assertEqual(result["plans"][0]["prices"][0]["amount"], 49.99)
        self.assertFalse(result["plans"][0]["prices"][0]["price_eligible"])

    def test_catalog_page_is_not_reported_as_stock(self):
        provider = {
            "id": "hostdare-lax-cn2",
            "provider": "HostDare",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "CN2",
            "url": "https://example.invalid/catalog",
            "stock_signal": "catalog",
        }
        result = check_html(provider, 200, "Order Now")
        self.assertEqual(result["status"], "catalog_only")

    def test_zgovps_whmcs_offer_parses_target_annual_plan_stock(self):
        provider = {
            "id": "zgovps-lax-special-52",
            "provider": "ZgoVPS",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "GIA / 9929 / CMIN2",
            "url": "https://clients.zgovps.com/index.php?/cart/special-offer/",
            "plan_name": "Los Angeles AMD Optimised VPS - Specials - Starter",
            "target_price": 52.0,
            "target_period": "year",
        }
        html = """
        <form method="post">
          <input name="id" type="hidden" value="134">
          <strong>Los Angeles AMD Optimised VPS - Specials - Starter</strong>
          <div><li>1 Core AMD EPYC</li><li>GIA&amp;9929&amp;CMIN2</li></div>
          <select name="cycle"><option value="a" selected>$52.00 USD Annually</option></select>
          <button disabled="disabled">Out of stock!</button>
        </form>
        <form method="post">
          <input name="id" type="hidden" value="121">
          <strong>HongKong AMD VPS - Specials - Starter</strong>
          <select name="cycle"><option value="a" selected>$52.00 USD Annually</option></select>
          <button>Continue</button>
        </form>
        """
        result = check_whmcs_offer_html(provider, 200, html)
        self.assertEqual(result["status"], "out_of_stock")
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual(result["plans"][0]["product_id"], 134)
        self.assertEqual(result["plans"][0]["price"]["amount"], 52.0)
        self.assertEqual(result["plans"][0]["price"]["period"], "year")
        self.assertTrue(result["plans"][0]["price"]["price_eligible"])
        self.assertFalse(result["plans"][0]["available"])

    def test_zgovps_whmcs_offer_parses_target_quarterly_plan_stock(self):
        provider = {
            "id": "zgovps-lax-optimized-starter-18-quarterly",
            "provider": "ZgoVPS",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "GIA / 9929 / CMIN2",
            "url": "https://clients.zgovps.com/index.php?/cart/los-angeles-amd-optimised-vps/",
            "plan_name": "Starter",
            "target_price": 18.0,
            "target_period": "quarter",
        }
        html = """
        <form method="post">
          <input name="id" type="hidden" value="142">
          <strong class="mb-3">Starter</strong>
          <select name="cycle">
            <option value="q" selected="selected">$18.00 USD Quarterly</option>
            <option value="s">$34.00 USD Semi-Annually</option>
          </select>
          <button disabled="disabled">Out of stock!</button>
        </form>
        """
        result = check_whmcs_offer_html(provider, 200, html)
        self.assertEqual(result["status"], "out_of_stock")
        self.assertEqual(result["plans"][0]["product_id"], 142)
        self.assertEqual(result["plans"][0]["price"]["period"], "quarter")
        self.assertEqual(result["plans"][0]["price"]["monthly_equivalent"], 6.0)
        self.assertTrue(result["plans"][0]["price"]["price_eligible"])
        self.assertFalse(result["plans"][0]["available"])

    def test_zgovps_52_dollar_offers_are_separate_default_sources(self):
        sources = {item["id"]: item for item in select_providers()}
        self.assertEqual(sources["zgovps-lax-special-52"]["target_price"], 52.0)
        self.assertEqual(sources["zgovps-lax-optimized-starter-18-quarterly"]["target_price"], 18.0)
        self.assertEqual(sources["zgovps-lax-optimized-starter-18-quarterly"]["target_period"], "quarter")
        self.assertEqual(sources["zgovps-hkg-special-52"]["target_price"], 52.0)
        self.assertEqual(sources["zgovps-lax-special-52"]["priority"], "cn2")

    def test_yt_net_lax_plans_are_separate_default_sources(self):
        sources = {item["id"]: item for item in select_providers() if item["provider"] == "YT.NET"}
        self.assertEqual(set(sources), {"yt-net-us-lax-a-22", "yt-net-us-lax-b-35"})
        self.assertEqual(sources["yt-net-us-lax-a-22"]["plan_name"], "US.LAX.A")
        self.assertEqual(sources["yt-net-us-lax-a-22"]["target_price"], 22.0)
        self.assertEqual(sources["yt-net-us-lax-b-35"]["plan_name"], "US.LAX.B")
        self.assertEqual(sources["yt-net-us-lax-b-35"]["target_price"], 35.0)

        monitor_rows = {row["id"]: row for row in monitorability(legacy=True) if row["provider"] == "YT.NET"}
        self.assertEqual(monitor_rows["yt-net-us-lax-a-22"]["level"], "order_signal")
        self.assertEqual(monitor_rows["yt-net-us-lax-b-35"]["level"], "order_signal")

    def test_dedione_html_parses_target_annual_product_card(self):
        provider = {
            "id": "dedione-lax-cmin2-1c1g10g-annual",
            "provider": "DediOne",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "CMIN2 / AS58807; CUII / AS9929; no CN2",
            "url": "https://dedione.com/store/los-angeles-kvm-vps-cmin2-cuii",
            "plan_name": "LAX.VPS.CMIN2.1C1G10G-Annual",
            "target_price": 29.99,
            "target_period": "year",
        }
        html = """
        <div class="package" id="product243">
          <h3 class="package-title">LAX.VPS.CMIN2.1C1G10G-Annual</h3>
          <div class="price-amount">$29.99 USD</div>
          <div class="price-cycle">Annually</div>
          <a class="btn btn-primary btn-order-now">Order Now</a>
        </div>
        <div class="package" id="product244">
          <h3 class="package-title">LAX.VPS.CMIN2.2C2G20G-Annual</h3>
          <div class="price-amount">$59.99 USD</div>
          <div class="price-cycle">Annually</div>
          <a class="btn btn-primary btn-order-now">Order Now</a>
        </div>
        """
        result = check_dedione_html(provider, 200, html)
        self.assertEqual(result["status"], "available")
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual(result["plans"][0]["price"]["amount"], 29.99)
        self.assertEqual(result["plans"][0]["price"]["monthly_equivalent"], 2.5)
        self.assertTrue(result["plans"][0]["price"]["price_eligible"])
        self.assertTrue(result["plans"][0]["available"])

    def test_dedione_html_marks_target_product_without_order_action_sold_out(self):
        provider = {
            "id": "dedione-lax-cmin2-1c1g10g-annual",
            "provider": "DediOne",
            "region": "Los Angeles, US",
            "priority": "cn2",
            "network": "CMIN2 / AS58807; CUII / AS9929; no CN2",
            "url": "https://dedione.com/store/los-angeles-kvm-vps-cmin2-cuii",
            "plan_name": "LAX.VPS.CMIN2.1C1G10G-Annual",
            "target_price": 29.99,
            "target_period": "year",
        }
        html = """
        <div class="package" id="product243">
          <h3 class="package-title">LAX.VPS.CMIN2.1C1G10G-Annual</h3>
          <div class="price-amount">$29.99 USD</div>
          <div class="price-cycle">Annually</div>
          <span>Out of stock</span>
        </div>
        """
        result = check_dedione_html(provider, 200, html)
        self.assertEqual(result["status"], "out_of_stock")
        self.assertFalse(result["plans"][0]["available"])

    def test_expired_manual_lightlayer_snapshots_are_absent_from_legacy_sources(self):
        rows = monitorability(legacy=True, all_providers=True)
        self.assertNotIn("LightLayer", {row["provider"] for row in rows})
        self.assertIn("DediOne", {row["provider"] for row in rows})

    def test_novixlink_sources_are_separate_cn2_stock_sources(self):
        sources = {item["id"]: item for item in select_providers()}
        self.assertEqual(
            sources["novixlink-ntt-isp-vps"]["url"],
            "https://novixlink.com/store/nttispipvps",
        )
        self.assertEqual(
            sources["novixlink-gtt-isp-vps"]["url"],
            "https://novixlink.com/store/us-lacup-isp",
        )
        self.assertEqual(sources["novixlink-ntt-isp-vps"]["priority"], "cn2")

    def test_default_selection_is_the_focus_group(self):
        focused = {item["id"] for item in select_providers()}
        self.assertIn("colocrossing-cloud-vps-1gb", focused)
        self.assertIn("colocrossing-cloud-vps-2gb", focused)
        self.assertIn("buyvm-lv", focused)
        self.assertIn("greencloud-store", focused)
        self.assertIn("dmit-x", focused)
        self.assertIn("hostdare-lax-cn2", focused)
        self.assertIn("hostdare-lax-cn2-amd", focused)
        self.assertIn("hostdare-lax-cn2-hdd", focused)
        self.assertIn("bwh-lax-cn2", focused)
        self.assertIn("bytevirt-jp-isp-1024-monthly", focused)
        self.assertIn("bytevirt-lax-cn2-gia-1024-monthly", focused)
        self.assertIn("zgovps-lax-optimized-starter-18-quarterly", focused)
        self.assertIn("dedione-lax-cmin2-1c1g10g-annual", focused)
        self.assertNotIn("greencloud-x", focused)
        self.assertNotIn("racknerd-lax", focused)
        self.assertNotIn("cloudcone-lax", focused)

    def test_all_selection_includes_low_priority_fallbacks(self):
        all_ids = {item["id"] for item in select_providers(all_providers=True)}
        self.assertNotIn("cloudcone-lax", all_ids)
        self.assertNotIn("racknerd-lax", all_ids)

    def test_default_sources_include_social_checks_for_default_providers(self):
        sources = {item["id"] for item in select_sources()}
        self.assertIn("dmit-x", sources)
        self.assertIn("dmit-reddit", sources)
        self.assertIn("racknerd-reddit", sources)
        self.assertIn("racknerd-x", sources)
        self.assertIn("cloudcone-x", sources)
        self.assertIn("cloudcone-reddit", sources)
        self.assertNotIn("buyvm-x", sources)
        self.assertNotIn("greencloud-reddit", sources)
        self.assertNotIn("hostdare-x", sources)
        self.assertNotIn("bwh-reddit", sources)
        self.assertIn("vps-discovery-reddit-vps-restock", sources)
        self.assertIn("vps-discovery-x-cn2-vps", sources)

    def test_default_sources_put_exa_before_social_discovery(self):
        source_ids = [item["id"] for item in select_sources()]

        self.assertLess(
            source_ids.index("vps-discovery-exa-vps"),
            source_ids.index("dmit-x"),
        )
        self.assertLess(
            source_ids.index("vps-discovery-exa-vps"),
            source_ids.index("vps-discovery-reddit-vps-restock"),
        )

    def test_parse_exa_results_normalizes_published_web_results(self):
        published = "2026-07-23T12:00:00.000Z"
        stdout = json.dumps(
            {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Title: NovaHost VPS restock\n"
                            "URL: https://novahost.example/vps\n"
                            "Published: %s\n"
                            "Author: VPS Watcher\n"
                            "Highlights:\n"
                            "NovaHost VPS restock in Los Angeles CN2 GIA $5/mo, "
                            "2GB RAM, 40GB NVMe, available now."
                        )
                        % published,
                    }
                ]
            }
        )

        posts = vps_stock._parse_exa_results(stdout)

        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["title"], "NovaHost VPS restock")
        self.assertEqual(posts[0]["url"], "https://novahost.example/vps")
        self.assertEqual(posts[0]["createdAtISO"], published)

    @patch("vps_stock._run_exa")
    def test_exa_discovery_uses_shared_concrete_evidence_filter(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = json.dumps(
            {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Title: NovaHost VPS restock\n"
                            "URL: https://novahost.example/vps\n"
                            "Published: %s\n"
                            "Author: VPS Watcher\n"
                            "Highlights:\n"
                            "NovaHost VPS restock in Los Angeles CN2 GIA $5/mo, "
                            "2GB RAM, 40GB NVMe, available now."
                        )
                        % datetime.now(timezone.utc).isoformat(),
                    }
                ]
            }
        )
        provider = {
            "id": "vps-discovery-exa-vps",
            "provider": "VPS discovery",
            "region": "global",
            "kind": "exa_discovery",
            "priority": "value",
            "network": "web discovery leads",
            "url": "https://exa.ai/",
            "exa_query": "recent VPS restock sale",
        }

        result = check_exa_discovery(provider)

        self.assertEqual(result["status"], "lead")
        self.assertEqual(result["posts"][0]["provider"], "NovaHost")
        self.assertTrue(result["posts"][0]["id"].startswith("exa:"))
        command = run.call_args.args[0]
        self.assertEqual(command[0:3], ["mcporter", "call", "exa.web_search_exa"])
        self.assertIn("--output", command)

    @patch("vps_stock._run_exa")
    def test_exa_discovery_reports_mcporter_failure(self, run):
        run.return_value.returncode = 1
        run.return_value.stdout = ""
        run.return_value.stderr = "Unknown MCP server 'exa'."
        provider = {
            "id": "vps-discovery-exa-vps",
            "provider": "VPS discovery",
            "region": "global",
            "kind": "exa_discovery",
            "priority": "value",
            "network": "web discovery leads",
            "url": "https://exa.ai/",
            "exa_query": "recent VPS restock sale",
        }

        result = check_exa_discovery(provider)

        self.assertEqual(result["status"], "unreachable")
        self.assertIn("Unknown MCP server", result["reason"])

    def test_non_social_selection_excludes_x_and_reddit_sources(self):
        sources = {item["id"] for item in select_non_social_providers()}
        self.assertIn("buyvm-lv", sources)
        self.assertIn("greencloud-store", sources)
        self.assertIn("bwh-lax-cn2", sources)
        self.assertNotIn("dmit-x", sources)
        self.assertNotIn("racknerd-lax", sources)
        self.assertNotIn("cloudcone-lax", sources)

    def test_monitorability_describes_non_social_boundaries(self):
        rows = {item["id"]: item for item in monitorability(legacy=True)}
        self.assertEqual(rows["buyvm-lv"]["level"], "stock")
        self.assertEqual(rows["buyvm-ny"]["level"], "stock")
        self.assertEqual(rows["buyvm-miami"]["level"], "stock")
        self.assertEqual(rows["buyvm-switzerland"]["level"], "stock")
        self.assertEqual(rows["greencloud-store"]["level"], "stock")
        self.assertEqual(rows["hostdare-lax-cn2"]["level"], "stock")
        self.assertEqual(rows["hostdare-lax-cn2-amd"]["level"], "stock")
        self.assertEqual(rows["hostdare-lax-cn2-hdd"]["level"], "stock")
        self.assertEqual(rows["bwh-lax-cn2"]["level"], "stock")
        self.assertEqual(rows["zgovps-lax-special-52"]["level"], "stock")
        self.assertEqual(rows["zgovps-lax-optimized-starter-18-quarterly"]["level"], "stock")
        self.assertEqual(rows["dedione-lax-cmin2-1c1g10g-annual"]["level"], "order_signal")
        self.assertEqual(rows["zgovps-hkg-special-52"]["level"], "stock")
        self.assertEqual(rows["novixlink-ntt-isp-vps"]["level"], "stock")
        self.assertEqual(rows["novixlink-gtt-isp-vps"]["level"], "stock")
        self.assertEqual(rows["colocrossing-cloud-vps-1gb"]["level"], "order_signal")
        self.assertEqual(rows["colocrossing-cloud-vps-2gb"]["level"], "order_signal")
        self.assertNotIn("dmit-x", rows)
        self.assertNotIn("racknerd-lax", rows)

    def test_cn2_selection_keeps_official_cn2_and_dmit_social_sources(self):
        sources = {item["id"] for item in select_sources(cn2_only=True)}
        self.assertEqual(
            sources,
            {
                "dmit-x",
                "hostdare-lax-cn2",
                "hostdare-lax-cn2-amd",
                "hostdare-lax-cn2-hdd",
                "bwh-lax-cn2",
                "novixlink-ntt-isp-vps",
                "novixlink-gtt-isp-vps",
                "zgovps-lax-special-52",
                "zgovps-lax-optimized-starter-18-quarterly",
                "dedione-lax-cmin2-1c1g10g-annual",
                "bytevirt-lax-cn2-gia-1024-monthly",
                "dmit-reddit",
                "vps-discovery-reddit-cn2-vps",
                "vps-discovery-x-cn2-vps",
                "vps-discovery-exa-cn2-vps",
            },
        )

    @patch("vps_stock._run_twitter_opencli")
    def test_twitter_check_reports_community_restock_lead(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = json.dumps(
            {
                "data": [
                    {
                        "id": "123",
                        "text": "DMIT 洛杉矶补货了，快去看看。",
                        "author": {"screenName": "vps_watcher"},
                        "created_at": "Sun Jul 12 00:00:00 +0000 2026",
                    },
                    {
                        "id": "456",
                        "text": "DMIT 补货后已经被抢空。",
                        "author": {"screenName": "vps_watcher"},
                        "createdAtISO": "2026-07-12T00:00:00+00:00",
                    },
                    {
                        "id": "789",
                        "text": "DMIT 补货了，使用我的优惠码购买。",
                        "author": {"screenName": "promoter"},
                        "createdAtISO": "2026-07-12T00:00:00+00:00",
                    },
                ]
            }
        )
        provider = {
            "id": "dmit-x",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community X leads",
            "url": "https://x.com/search?q=DMIT",
            "twitter_query": "DMIT 补货",
            "twitter_keywords": ["dmit"],
            "twitter_official": False,
        }
        result = check_twitter(provider, since="2026-07-01")
        self.assertEqual(result["status"], "lead")
        self.assertEqual(result["confidence"], "low")
        self.assertEqual([post["id"] for post in result["posts"]], ["x:123"])

    @patch("vps_stock._run_twitter_opencli")
    def test_twitter_default_search_window_is_three_days(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = json.dumps({"data": []})
        provider = {
            "id": "dmit-x",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community X leads",
            "url": "https://x.com/search?q=DMIT",
            "twitter_query": "DMIT",
            "twitter_keywords": ["dmit"],
        }
        check_twitter(provider)
        command = run.call_args.args[0]
        self.assertIn("since:%s" % (date.today() - timedelta(days=3)).isoformat(), command[3])
        self.assertEqual(command[command.index("--limit") + 1], "10")

    @patch("vps_stock._run_twitter_opencli")
    def test_twitter_check_uses_opencli_directly(self, opencli):
        opencli.return_value.returncode = 0
        opencli.return_value.stderr = ""
        opencli.return_value.stdout = json.dumps(
            [
                {
                    "id": "789",
                    "text": "DMIT 洛杉矶补货了。",
                    "author": "vps_watcher",
                    "created_at": "Fri Jul 17 06:36:38 +0000 2026",
                }
            ]
        )
        provider = {
            "id": "dmit-x",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community X leads",
            "url": "https://x.com/search?q=DMIT",
            "twitter_query": "DMIT",
            "twitter_keywords": ["dmit"],
        }

        result = check_twitter(provider, since="2026-07-15")

        self.assertEqual(result["status"], "lead")
        self.assertEqual(result["posts"][0]["id"], "x:789")
        fallback_command = opencli.call_args.args[0]
        self.assertIn("since:2026-07-15", fallback_command[3])
        self.assertEqual(fallback_command[fallback_command.index("--limit") + 1], "10")

    @patch("vps_stock.check_twitter")
    def test_social_provider_uses_social_timeout(self, check):
        provider = {
            "id": "dmit-x",
            "provider": "DMIT",
            "kind": "twitter_search",
            "region": "US",
            "priority": "cn2",
            "network": "community X leads",
            "url": "https://x.com/search?q=DMIT",
            "twitter_query": "DMIT",
        }
        check.return_value = {"id": "dmit-x"}

        result = check_provider(provider, timeout=15, social_timeout=30)

        self.assertEqual(result["id"], "dmit-x")
        check.assert_called_once_with(provider, 30)

    @patch("vps_stock.fetch")
    def test_run_checks_fetches_a_shared_official_url_once(self, fetch):
        fetch.return_value = (200, "<html><body>Order Now</body></html>")
        base = {
            "provider": "Official",
            "region": "US",
            "priority": "value",
            "network": "web",
            "url": "https://example.com/store",
            "kind": "html",
        }
        providers = [
            {**base, "id": "official-plan-a"},
            {**base, "id": "official-plan-b"},
        ]

        results = vps_stock.run_checks(providers, timeout=5, social_timeout=5)

        self.assertEqual([result["status"] for result in results], ["available", "available"])
        fetch.assert_called_once_with("https://example.com/store", timeout=5)

    @patch("vps_stock.time.sleep")
    @patch("vps_stock.fetch")
    def test_official_fetch_retries_one_transient_network_failure(self, fetch, sleep):
        fetch.side_effect = [
            RuntimeError("temporary reset"),
            (200, "<html><body>Order Now</body></html>"),
        ]
        provider = {
            "id": "official",
            "provider": "Official",
            "region": "US",
            "priority": "value",
            "network": "web",
            "url": "https://example.com/store",
            "kind": "html",
        }

        result = check_provider(provider, timeout=5)

        self.assertEqual(result["status"], "available")
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once()

    @patch("vps_stock.time.monotonic", side_effect=[0.0, 5.1])
    @patch("vps_stock.time.sleep")
    @patch("vps_stock.fetch", side_effect=RuntimeError("timed out"))
    def test_official_fetch_does_not_retry_after_its_timeout_budget(
        self, fetch, sleep, monotonic
    ):
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            vps_stock._fetch_official("https://example.com/store", timeout=5)

        fetch.assert_called_once_with("https://example.com/store", timeout=5)
        sleep.assert_not_called()

    def test_opencli_legacy_timestamp_is_normalized_to_iso(self):
        posts = _parse_twitter_posts(
            json.dumps([{"id": "1", "text": "restock", "author": "w", "created_at": "Fri Jul 17 06:36:38 +0000 2026"}]),
            source="opencli",
        )
        self.assertEqual(posts[0]["createdAtISO"], "2026-07-17T06:36:38+00:00")

    def test_discovery_keeps_opencli_lead_carrying_a_legacy_timestamp(self):
        now = 2_000_000_000
        text = "NovaHost VPS restock: Los Angeles CN2 GIA $5/mo, 2GB RAM, 40GB NVMe, currently in stock."
        posts = _parse_twitter_posts(
            json.dumps([{"id": "np", "text": text, "author": "vps_user", "created_at": "Tue May 17 12:00:00 +0000 2033"}]),
            source="opencli",
        )

        leads = filter_discovery_posts(posts, now=now, source="x")

        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["provider"], "NovaHost")

    @patch("vps_stock._run_reddit_opencli")
    def test_reddit_check_reports_recent_restock_lead(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        recent_timestamp = time.time() - 3600
        run.return_value.stdout = json.dumps(
            [
                {
                    "id": "abc",
                    "title": "RackNerd VPS restock is live",
                    "selftext": "Limited sale inventory is available.",
                    "author": "vps_user",
                    "created_utc": recent_timestamp,
                    "url": "https://www.reddit.com/r/example/comments/abc",
                },
                {
                    "id": "def",
                    "title": "RackNerd stock sold out",
                    "selftext": "",
                    "author": "vps_user",
                    "created_utc": recent_timestamp,
                    "url": "https://www.reddit.com/r/example/comments/def",
                },
            ]
        )
        provider = {
            "id": "racknerd-reddit",
            "provider": "RackNerd",
            "region": "US",
            "priority": "value",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=RackNerd",
            "reddit_query": "RackNerd",
            "reddit_keywords": ["racknerd"],
        }
        result = check_reddit(provider)
        self.assertEqual(result["status"], "lead")
        self.assertEqual([post["id"] for post in result["posts"]], ["reddit:abc"])

    def test_reddit_opencli_timeout_terminates_process_group(self):
        runner = getattr(vps_stock, "_run_reddit_opencli", None)
        self.assertIsNotNone(runner)
        command = ["opencli", "reddit", "search", "cheap VPS"]
        process = unittest.mock.MagicMock()
        process.pid = 12345
        process.communicate.side_effect = subprocess.TimeoutExpired(command, 10)
        process.wait.return_value = None

        with patch("vps_stock.subprocess.Popen", return_value=process):
            with patch("vps_stock.os.killpg") as killpg:
                with self.assertRaises(RuntimeError):
                    runner(command, timeout=10, env={})

        killpg.assert_called_once_with(12345, signal.SIGTERM)

    def test_twitter_opencli_timeout_terminates_process_group(self):
        runner = getattr(vps_stock, "_run_twitter_opencli", None)
        self.assertIsNotNone(runner)
        command = ["opencli", "twitter", "search", "DMIT"]
        process = unittest.mock.MagicMock()
        process.pid = 23456
        process.communicate.side_effect = subprocess.TimeoutExpired(command, 10)
        process.wait.return_value = None

        with patch("vps_stock.subprocess.Popen", return_value=process):
            with patch("vps_stock.os.killpg") as killpg:
                with self.assertRaises(RuntimeError):
                    runner(command, timeout=10, env={})

        killpg.assert_called_once_with(23456, signal.SIGTERM)

    @patch("vps_stock._run_reddit_opencli")
    def test_reddit_cli_env_restores_user_command_paths(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = "[]"
        provider = {
            "id": "racknerd-reddit",
            "provider": "RackNerd",
            "region": "US",
            "priority": "value",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=RackNerd",
            "reddit_query": "RackNerd",
            "reddit_keywords": ["racknerd"],
        }

        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            check_reddit(provider)

        command_path = run.call_args.args[2]["PATH"].split(os.pathsep)
        self.assertIn(str(Path.home() / ".npm-global" / "bin"), command_path)
        self.assertIn("/usr/local/bin", command_path)
        self.assertIn("/opt/homebrew/bin", command_path)
        self.assertIn("/usr/bin", command_path)

    @patch("vps_stock._run_reddit_opencli")
    def test_reddit_excludes_posts_older_than_three_days(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = json.dumps(
            [
                {
                    "id": "recent",
                    "title": "RackNerd VPS restock is live",
                    "selftext": "Limited sale inventory is available.",
                    "author": "vps_user",
                    "created_utc": int(time.time()) - 2 * 24 * 60 * 60,
                    "url": "https://www.reddit.com/r/example/comments/recent",
                },
                {
                    "id": "old",
                    "title": "RackNerd VPS restock is live",
                    "selftext": "Limited sale inventory is available.",
                    "author": "vps_user",
                    "created_utc": int(time.time()) - 4 * 24 * 60 * 60,
                    "url": "https://www.reddit.com/r/example/comments/old",
                },
            ]
        )
        provider = {
            "id": "racknerd-reddit",
            "provider": "RackNerd",
            "region": "US",
            "priority": "value",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=RackNerd",
            "reddit_query": "RackNerd",
            "reddit_keywords": ["racknerd"],
        }
        result = check_reddit(provider)
        self.assertEqual([post["id"] for post in result["posts"]], ["reddit:recent"])

    @patch("vps_stock.fetch")
    @patch("vps_stock._run_reddit_opencli")
    def test_reddit_falls_back_to_public_json_after_opencli_html_error(self, run, fetch):
        run.return_value.returncode = 1
        run.return_value.stderr = "SyntaxError: Unexpected token '<'"
        run.return_value.stdout = "<body class=error>blocked</body>"
        fetch.return_value = (
            200,
            json.dumps(
                {
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "id": "fallback",
                                    "title": "RackNerd VPS restock is live",
                                    "selftext": "Limited sale inventory is available.",
                                    "author": "vps_user",
                                    "created_utc": time.time() - 3600,
                                    "url": "https://www.reddit.com/r/example/comments/fallback",
                                }
                            }
                        ]
                    }
                }
            ),
        )
        provider = {
            "id": "racknerd-reddit",
            "provider": "RackNerd",
            "region": "US",
            "priority": "value",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=RackNerd",
            "reddit_query": "RackNerd",
            "reddit_keywords": ["racknerd"],
        }

        result = check_reddit(provider)

        self.assertEqual(result["status"], "lead")
        self.assertEqual([post["id"] for post in result["posts"]], ["reddit:fallback"])
        self.assertIn("search.json", fetch.call_args.args[0])

    @patch("vps_stock.fetch")
    @patch("vps_stock._run_reddit_opencli")
    def test_reddit_falls_back_to_atom_after_json_is_forbidden(self, run, fetch):
        run.return_value.returncode = 1
        run.return_value.stderr = "Detached while handling command"
        run.return_value.stdout = ""
        updated = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        atom = """
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <author><name>vps_user</name></author>
            <content type="html">&lt;div&gt;Limited sale inventory is available.&lt;/div&gt;</content>
            <id>t3_atom-fallback</id>
            <link href="https://www.reddit.com/r/example/comments/atom-fallback/" />
            <updated>%s</updated>
            <title>RackNerd VPS restock is live</title>
          </entry>
        </feed>
        """ % updated
        fetch.side_effect = [(403, "blocked"), (200, atom)]
        provider = {
            "id": "racknerd-reddit",
            "provider": "RackNerd",
            "region": "US",
            "priority": "value",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=RackNerd",
            "reddit_query": "RackNerd",
            "reddit_keywords": ["racknerd"],
        }

        result = check_reddit(provider)

        self.assertEqual(result["status"], "lead")
        self.assertEqual([post["id"] for post in result["posts"]], ["reddit:atom-fallback"])
        self.assertIn("search.rss", fetch.call_args_list[1].args[0])

    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_main_stdout_keeps_transition_summary_parseable(self, select_sources_mock, check_provider_mock):
        provider = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=DMIT",
            "kind": "reddit_search",
        }
        result = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "status": "lead",
            "confidence": "low",
            "posts": [{"id": "reddit:new"}],
        }
        select_sources_mock.return_value = [provider]
        check_provider_mock.return_value = result

        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            stdout = io.StringIO()
            with patch("sys.stdout", stdout):
                exit_code = main(["--legacy", "--state-file", str(state_file)])

        self.assertEqual(exit_code, 0)
        output = json.loads(stdout.getvalue())
        self.assertIn("transitions", output)
        self.assertEqual(output["transitions"], [])
        self.assertTrue(output["baseline_created"])
        self.assertNotIn("items", output)

    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_main_persists_run_report_and_previous_state(self, select_sources_mock, check_provider_mock):
        provider = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=DMIT",
            "kind": "reddit_search",
        }
        old_state = {
            "dmit-reddit": {
                "id": "dmit-reddit",
                "status": "lead",
                "posts": [{"id": "reddit:old"}],
            }
        }
        result = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "status": "lead",
            "confidence": "low",
            "posts": [{"id": "reddit:new"}],
        }
        select_sources_mock.return_value = [provider]
        check_provider_mock.return_value = result

        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            state_file.write_text(json.dumps(old_state), encoding="utf-8")
            with patch("sys.stdout", io.StringIO()):
                exit_code = main(["--legacy", "--state-file", str(state_file)])

            previous_state = json.loads(Path(str(state_file) + ".prev").read_text(encoding="utf-8"))
            run_report = json.loads(Path(str(state_file) + ".last-run.json").read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertEqual(previous_state, old_state)
        self.assertEqual(run_report["transitions"][0]["event"], "social_lead")
        self.assertEqual(run_report["transitions"][0]["new_post_ids"], ["reddit:new"])
        self.assertEqual(run_report["exceptions"], [])

    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_main_preserves_unselected_and_failed_last_good_state(
        self, select_sources_mock, check_provider_mock
    ):
        provider = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "priority": "cn2",
            "network": "community Reddit leads",
            "url": "https://www.reddit.com/search/?q=DMIT",
            "kind": "reddit_search",
        }
        old_state = {
            "dmit-reddit": {
                "id": "dmit-reddit",
                "provider": "DMIT",
                "status": "lead",
                "posts": [{"id": "reddit:known", "created_at": time.time()}],
            },
            "omitted-official": {
                "id": "omitted-official",
                "provider": "Other",
                "status": "out_of_stock",
            },
        }
        failed = {
            "id": "dmit-reddit",
            "provider": "DMIT",
            "region": "US",
            "status": "unreachable",
            "confidence": "none",
            "reason": "temporary timeout",
        }
        select_sources_mock.return_value = [provider]
        check_provider_mock.return_value = failed

        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            state_file.write_text(json.dumps(old_state), encoding="utf-8")
            stdout = io.StringIO()
            with patch("sys.stdout", stdout):
                exit_code = main(["--legacy", "--state-file", str(state_file)])
            saved = json.loads(state_file.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertEqual(saved["dmit-reddit"]["status"], "lead")
        self.assertIn("omitted-official", saved)
        output = json.loads(stdout.getvalue())
        self.assertEqual(output["run_status"], "degraded")
        self.assertEqual(output["exceptions"][0]["id"], "dmit-reddit")

    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_main_rejects_invalid_state_without_fetch_or_overwrite(
        self, select_sources_mock, check_provider_mock
    ):
        select_sources_mock.return_value = []
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            original = "[]\n"
            state_file.write_text(original, encoding="utf-8")
            with patch("sys.stderr", io.StringIO()):
                exit_code = main(["--legacy", "--state-file", str(state_file)])

            self.assertEqual(exit_code, 2)
            self.assertEqual(state_file.read_text(encoding="utf-8"), original)
            check_provider_mock.assert_not_called()

    @patch("vps_stock.check_provider")
    def test_run_checks_isolates_provider_errors_and_circuit_breaks_x_429(self, check):
        providers = [
            {
                "id": "x-first",
                "provider": "X",
                "region": "global",
                "priority": "value",
                "network": "social",
                "url": "https://x.com/search?q=first",
                "kind": "twitter_search",
            },
            {
                "id": "x-second",
                "provider": "X",
                "region": "global",
                "priority": "value",
                "network": "social",
                "url": "https://x.com/search?q=second",
                "kind": "twitter_discovery",
            },
            {
                "id": "official",
                "provider": "Official",
                "region": "US",
                "priority": "value",
                "network": "web",
                "url": "https://example.com",
                "kind": "html",
            },
        ]
        check.side_effect = [
            {
                "id": "x-first",
                "provider": "X",
                "status": "unreachable",
                "reason": "HTTP 429: retry after cooldown",
            },
            ValueError("parser drift"),
        ]

        results = vps_stock.run_checks(providers, timeout=5, social_timeout=5)

        self.assertEqual([item["id"] for item in results], ["x-first", "x-second", "official"])
        self.assertEqual(results[1]["status"], "skipped_dependency")
        self.assertEqual(results[2]["status"], "unreachable")
        self.assertIn("ValueError", results[2]["reason"])
        self.assertEqual(check.call_count, 2)

    @patch("vps_stock.check_provider")
    def test_run_checks_marks_remaining_sources_when_run_deadline_is_exhausted(self, check):
        provider = {
            "id": "official",
            "provider": "Official",
            "region": "US",
            "priority": "value",
            "network": "web",
            "url": "https://example.com",
            "kind": "html",
        }
        with patch("vps_stock.time.monotonic", side_effect=[0.0, 2.0]):
            results = vps_stock.run_checks(
                [provider],
                timeout=5,
                social_timeout=5,
                run_timeout=1,
            )

        self.assertEqual(results[0]["status"], "skipped_dependency")
        check.assert_not_called()

    def test_atomic_write_keeps_existing_file_if_replace_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("old\n", encoding="utf-8")
            with patch("vps_stock.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    vps_stock._atomic_write_text(path, "new\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "old\n")

    @patch("vps_stock._notify")
    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_notification_failure_keeps_pending_event_without_repeating_transition(
        self, select_sources_mock, check_provider_mock, notify
    ):
        provider = {
            "id": "official",
            "provider": "Official",
            "region": "US",
            "priority": "value",
            "network": "web",
            "url": "https://example.com/store",
            "kind": "html",
        }
        old_state = {
            "official": {
                "id": "official",
                "provider": "Official",
                "status": "out_of_stock",
            }
        }
        available = {
            "id": "official",
            "provider": "Official",
            "region": "US",
            "status": "available",
            "confidence": "high",
            "plans": [],
        }
        select_sources_mock.return_value = [provider]
        check_provider_mock.return_value = available
        notify.side_effect = [RuntimeError("webhook down"), None]

        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            pending_file = Path(str(state_file) + ".pending-notification.json")
            state_file.write_text(json.dumps(old_state), encoding="utf-8")
            with patch("sys.stderr", io.StringIO()):
                first_exit = main(
                    [
                        "--legacy",
                        "--state-file",
                        str(state_file),
                        "--notify-url",
                        "https://notify.example/hook",
                    ]
                )
            self.assertEqual(first_exit, 2)
            self.assertTrue(pending_file.exists())
            self.assertEqual(
                json.loads(state_file.read_text(encoding="utf-8"))["official"]["status"],
                "available",
            )

            stdout = io.StringIO()
            with patch("sys.stdout", stdout):
                second_exit = main(
                    [
                        "--legacy",
                        "--state-file",
                        str(state_file),
                        "--notify-url",
                        "https://notify.example/hook",
                    ]
                )

            self.assertEqual(second_exit, 0)
            self.assertFalse(pending_file.exists())
            self.assertEqual(json.loads(stdout.getvalue())["transitions"], [])
            self.assertEqual(notify.call_count, 2)

    def test_new_twitter_post_is_a_transition(self):
        result = {
            "id": "dmit-x",
            "status": "lead",
            "posts": [{"id": "123"}],
        }
        old = {
            "dmit-x": {"status": "lead", "posts": [{"id": "100"}]}
        }
        transitions = find_transitions([result], old)
        self.assertEqual(len(transitions), 1)
        self.assertEqual(transitions[0]["event"], "social_lead")

    def test_seen_social_post_is_not_repeated_after_empty_success(self):
        result = {
            "id": "dmit-x",
            "status": "lead",
            "posts": [{"id": "x:known"}],
        }
        old = {
            "dmit-x": {
                "status": "no_recent_signal",
                "posts": [],
                "seen_post_ids": ["x:known"],
            }
        }
        self.assertEqual(find_transitions([result], old), [])

    def test_source_recovery_after_initial_failure_only_establishes_baseline(self):
        failed = {
            "id": "new-official",
            "provider": "New Official",
            "region": "US",
            "status": "unreachable",
            "reason": "temporary timeout",
        }
        state = vps_stock.merge_state({}, [failed])
        self.assertEqual(state["new-official"]["status"], "unobserved")
        self.assertEqual(
            state["new-official"]["last_attempt"]["status"],
            "unreachable",
        )

        available = {
            "id": "new-official",
            "provider": "New Official",
            "region": "US",
            "status": "available",
        }
        self.assertEqual(find_transitions([available], state), [])

    def test_failed_attempt_preserves_last_good_status_and_records_attempt(self):
        old = {
            "official": {
                "id": "official",
                "provider": "Official",
                "status": "available",
            }
        }
        failed = {
            "id": "official",
            "provider": "Official",
            "status": "unknown",
            "reason": "parser drift",
        }

        merged = vps_stock.merge_state(old, [failed])

        self.assertEqual(merged["official"]["status"], "available")
        self.assertEqual(merged["official"]["last_attempt"]["status"], "unknown")

    def test_discovery_filter_keeps_recent_concrete_unlisted_vps_lead(self):
        now = 2_000_000_000
        posts = [
            {
                "id": "new-provider",
                "title": "NovaHost VPS restock: Los Angeles CN2 GIA $5/mo",
                "selftext": "2GB RAM, 40GB NVMe, 2TB traffic, currently in stock.",
                "author": "vps_user",
                "created_utc": now - 24 * 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/new-provider",
            }
        ]

        leads = filter_discovery_posts(posts, now=now)

        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["id"], "reddit:new-provider")
        self.assertEqual(leads[0]["label"], "待官网复核线索")
        self.assertEqual(leads[0]["provider"], "NovaHost")
        self.assertEqual(leads[0]["prices"][0]["monthly_equivalent"], 5.0)
        self.assertIn("CN2", leads[0]["evidence"]["routes"])

    def test_discovery_filter_rejects_noise_old_sold_out_and_over_budget_posts(self):
        now = 2_000_000_000
        posts = [
            {
                "id": "referral",
                "title": "Cheap VPS referral code",
                "selftext": "Use my invite link for a discount.",
                "author": "affiliate",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/referral",
            },
            {
                "id": "old",
                "title": "Old VPS restock $5/mo",
                "selftext": "CN2 and in stock.",
                "author": "vps_user",
                "created_utc": now - 4 * 24 * 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/old",
            },
            {
                "id": "sold-out",
                "title": "VPS restock sold out",
                "selftext": "CN2, $5/mo, no stock left.",
                "author": "vps_user",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/sold-out",
            },
            {
                "id": "expensive",
                "title": "Premium VPS sale $25/mo",
                "selftext": "Los Angeles, 8GB RAM, available now.",
                "author": "vps_user",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/expensive",
            },
        ]

        self.assertEqual(filter_discovery_posts(posts, now=now), [])

    @patch("vps_stock._run_twitter_opencli")
    def test_twitter_discovery_uses_the_shared_concrete_evidence_filter(self, run):
        run.return_value.returncode = 0
        run.return_value.stderr = ""
        run.return_value.stdout = json.dumps(
            {
                "data": [
                    {
                        "id": "x-new-provider",
                        "text": "NovaHost VPS restock in Los Angeles CN2 GIA $5/mo, 2GB RAM, available now",
                        "author": {"screenName": "vps_watcher"},
                        "created_at": datetime.now(timezone.utc).strftime("%a %b %d %H:%M:%S +0000 %Y"),
                    }
                ]
            }
        )
        provider = {
            "id": "vps-discovery-x-vps-restock",
            "provider": "VPS discovery",
            "region": "global",
            "priority": "value",
            "network": "community discovery leads",
            "url": "https://x.com/search?q=VPS+restock",
            "twitter_query": "VPS restock",
        }

        result = check_twitter_discovery(provider)

        self.assertEqual(result["status"], "lead")
        self.assertEqual(result["posts"][0]["id"], "x:x-new-provider")
        self.assertEqual(result["posts"][0]["provider"], "NovaHost")

    def test_prune_state_posts_removes_social_posts_older_than_three_days(self):
        now = 2_000_000_000
        state = {
            "dmit-reddit": {
                "status": "lead",
                "posts": [
                    {"id": "reddit:recent", "created_at": now - 2 * 24 * 60 * 60},
                    {"id": "reddit:old", "created_at": now - 4 * 24 * 60 * 60},
                ],
            }
        }

        cleaned = prune_state_posts(state, now=now)

        self.assertEqual([post["id"] for post in cleaned["dmit-reddit"]["posts"]], ["reddit:recent"])
        self.assertEqual([post["id"] for post in state["dmit-reddit"]["posts"]], ["reddit:recent", "reddit:old"])

    def test_prune_state_posts_revalidates_discovery_filter_rules(self):
        now = 2_000_000_000
        state = {
            "vps-discovery-x-vps-sale": {
                "status": "lead",
                "posts": [
                    {
                        "id": "x:bad-ad",
                        "created_at": now - 60 * 60,
                        "title": "Forex copy trading sale",
                        "text": "$499 for 1 year, no VPS required.",
                        "url": "https://x.com/example/status/bad-ad",
                    }
                ],
            }
        }

        cleaned = prune_state_posts(state, now=now)

        self.assertEqual(cleaned["vps-discovery-x-vps-sale"]["posts"], [])

    def test_dedupe_discovery_results_keeps_one_copy_of_a_cross_query_post(self):
        results = [
            {"id": "vps-discovery-reddit-vps-sale", "status": "lead", "posts": [{"id": "reddit:same"}]},
            {"id": "vps-discovery-reddit-cheap-vps", "status": "lead", "posts": [{"id": "reddit:same"}]},
        ]

        cleaned = dedupe_discovery_results(results)

        self.assertEqual([post["id"] for post in cleaned[0]["posts"]], ["reddit:same"])
        self.assertEqual(cleaned[1]["posts"], [])
        self.assertEqual(cleaned[1]["status"], "no_recent_signal")

    @patch("vps_stock.check_provider")
    @patch("vps_stock.select_sources")
    def test_main_does_not_write_hidden_home_state(self, select_sources_mock, check_provider_mock):
        select_sources_mock.return_value = []
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            fake_home = Path(directory) / "home"
            with patch("vps_stock.Path.home", return_value=fake_home), patch(
                "sys.stdout", io.StringIO()
            ):
                exit_code = main(["--legacy", "--state-file", str(state_file)])

            self.assertEqual(exit_code, 0)
            self.assertFalse(fake_home.exists())
            check_provider_mock.assert_not_called()

    def test_discovery_filter_rejects_off_topic_ads_and_affiliate_articles(self):
        now = 2_000_000_000
        posts = [
            {
                "id": "forex-ad",
                "title": "Best US30 Forex copy trading flash sale",
                "selftext": "$499 for 1 year, no VPS or computer required.",
                "author": "trader",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/forex-ad",
            },
            {
                "id": "affiliate-vps",
                "title": "CN2 GIA VPS recommendations",
                "selftext": "搬瓦工和 DMIT 最近补货，闭眼冲。传送门: https://t.co/example",
                "author": "affiliate",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/affiliate-vps",
            },
            {
                "id": "serverless",
                "title": "Cheap VPS infrastructure is a serverless trap",
                "selftext": "Serverless costs $1.5/mo at small scale; this is a technical essay, not a VPS offer.",
                "author": "engineer",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/serverless",
            },
            {
                "id": "crypto-ad",
                "title": "VPS sale: build on the Robinhood Chain",
                "selftext": "Crypto infrastructure is available now for $1.2/mo with a limited sale.",
                "author": "crypto_marketer",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/crypto-ad",
            },
            {
                "id": "coupon-ad",
                "title": "CSTserver CN2 VPS restock",
                "selftext": "Los Angeles CN2, 16GB RAM, $9/mo, use coupon code CSTOU4.",
                "author": "vps_promoter",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/coupon-ad",
            },
            {
                "id": "generic-available",
                "title": "My AI coding setup is available for $1/mo",
                "selftext": "I use a VPS for development, but there is no provider, location, route, or configuration here.",
                "author": "developer",
                "created_utc": now - 60 * 60,
                "url": "https://www.reddit.com/r/example/comments/generic-available",
            },
        ]

        self.assertEqual(filter_discovery_posts(posts, now=now), [])


if __name__ == "__main__":
    unittest.main()
