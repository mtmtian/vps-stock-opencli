#!/usr/bin/env python3
"""Read-only stock monitor for VPS offers.

The monitor never logs in or adds an item to a cart.  It reports ``blocked``
when a provider's anti-bot page prevents an inventory check.
"""

from __future__ import annotations

import argparse
import hashlib
from html import unescape
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from itertools import chain
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

if __package__:
    from . import bytevirt_source, greencloud_source, wepc_source, yinnet_source, zgocloud_source
else:
    import bytevirt_source
    import greencloud_source
    import wepc_source
    import yinnet_source
    import zgocloud_source


def _external_command_env() -> Dict[str, str]:
    env = os.environ.copy()
    command_paths = [
        str(Path.home() / ".npm-global" / "bin"),
        str(Path.home() / ".local" / "bin"),
        "/usr/local/bin",
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
    ]
    command_paths.extend(env.get("PATH", "").split(os.pathsep))
    env["PATH"] = os.pathsep.join(dict.fromkeys(path for path in command_paths if path))
    return env


PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "buyvm-lv",
        "provider": "BuyVM",
        "region": "Las Vegas, US",
        "kind": "frantech_html",
        "url": "https://my.frantech.ca/cart.php?gid=37",
        "priority": "value",
        "network": "standard US West",
        "focus": True,
    },
    {
        "id": "buyvm-ny",
        "provider": "BuyVM",
        "region": "New York, US",
        "kind": "frantech_html",
        "url": "https://my.frantech.ca/cart.php?gid=38",
        "priority": "value",
        "network": "standard US East",
        "focus": True,
    },
    {
        "id": "buyvm-miami",
        "provider": "BuyVM",
        "region": "Miami, US",
        "kind": "frantech_html",
        "url": "https://my.frantech.ca/cart.php?gid=48",
        "priority": "value",
        "network": "standard US East",
        "focus": True,
    },
    {
        "id": "buyvm-switzerland",
        "provider": "BuyVM",
        "region": "Switzerland",
        "kind": "frantech_html",
        "url": "https://my.frantech.ca/cart.php?gid=39",
        "priority": "value",
        "network": "standard Europe",
        "focus": True,
    },
    {
        "id": "greencloud-store",
        "provider": "GreenCloud",
        "region": "US / Canada / Europe / Asia",
        "kind": "counted_html",
        "url": "https://greencloudvps.com/billing/store/",
        "fetch_url": "https://r.jina.ai/https://greencloudvps.com/billing/store/",
        "plan_prefixes": ["BudgetKVM"],
        "priority": "value",
        "network": "multi-location budget KVM",
        "focus": True,
    },
    {
        "id": "colocrossing-cloud-vps-1gb",
        "provider": "ColoCrossing",
        "region": "Multi-location; prefer Los Angeles if offered",
        "kind": "colocrossing_markdown",
        "url": "https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/1gb-ram",
        "fetch_url": "https://r.jina.ai/https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/1gb-ram",
        "plan_name": "Cloud Virtual Private Servers - 1GB RAM",
        "target_price": 3.95,
        "priority": "value",
        "network": "China optimization unconfirmed; await provider reply before purchase",
        "focus": True,
    },
    {
        "id": "colocrossing-cloud-vps-2gb",
        "provider": "ColoCrossing",
        "region": "Multi-location; prefer Los Angeles if offered",
        "kind": "colocrossing_markdown",
        "url": "https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/2gb-ram",
        "fetch_url": "https://r.jina.ai/https://cloud.colocrossing.com/index.php?rp=/store/cloud-virtual-private-servers/2gb-ram",
        "plan_name": "Cloud Virtual Private Servers - 2GB RAM",
        "target_price": 6.95,
        "priority": "value",
        "network": "China optimization unconfirmed; await provider reply before purchase",
        "focus": True,
    },
    {
        "id": "yt-net-us-lax-a-22",
        "provider": "YT.NET",
        "region": "Los Angeles, US",
        "kind": "yt_net_markdown",
        "url": "https://cloud.yt.net/deploy/us-lax",
        "fetch_url": "https://r.jina.ai/https://cloud.yt.net/deploy/us-lax",
        "plan_name": "US.LAX.A",
        "target_price": 22.0,
        "target_currency": "CNY",
        "target_period": "month",
        "priority": "value",
        "network": "Los Angeles premium route; China optimization unconfirmed",
        "focus": True,
    },
    {
        "id": "yt-net-us-lax-b-35",
        "provider": "YT.NET",
        "region": "Los Angeles, US",
        "kind": "yt_net_markdown",
        "url": "https://cloud.yt.net/deploy/us-lax",
        "fetch_url": "https://r.jina.ai/https://cloud.yt.net/deploy/us-lax",
        "plan_name": "US.LAX.B",
        "target_price": 35.0,
        "target_currency": "CNY",
        "target_period": "month",
        "priority": "value",
        "network": "Los Angeles premium route; China optimization unconfirmed",
        "focus": True,
    },
    {
        "id": "novixlink-ntt-isp-vps",
        "provider": "NovixLink",
        "region": "Los Angeles, US",
        "kind": "novixlink_markdown",
        "url": "https://novixlink.com/store/nttispipvps",
        "fetch_url": "https://r.jina.ai/http://novixlink.com/store/nttispipvps",
        "priority": "cn2",
        "network": "AS9929 / CMIN2 three-network optimized, NTT dual residential ISP",
        "focus": True,
    },
    {
        "id": "novixlink-gtt-isp-vps",
        "provider": "NovixLink",
        "region": "Los Angeles, US",
        "kind": "novixlink_markdown",
        "url": "https://novixlink.com/store/us-lacup-isp",
        "fetch_url": "https://r.jina.ai/http://novixlink.com/store/us-lacup-isp",
        "priority": "cn2",
        "network": "AS9929 / CMIN2 three-network optimized, GTT dual residential ISP",
        "focus": True,
    },
    {
        "id": "zorocloud-jp-titan-plus-138",
        "provider": "ZoroCloud",
        "region": "Japan",
        "kind": "zorocloud_html",
        "url": "https://my.zorocloud.com/store/jpisp",
        "plan_name": "JP-Titan-Plus",
        "target_price": 138.0,
        "target_currency": "CNY",
        "target_period": "month",
        "priority": "value",
        "network": "Japan residential dual ISP; provider claim",
        "focus": True,
    },
    {
        "id": "dmit-x",
        "provider": "DMIT",
        "region": "US / Japan / Hong Kong",
        "kind": "twitter_search",
        "url": "https://x.com/search?q=DMIT",
        "twitter_query": "DMIT",
        "twitter_keywords": ["dmit"],
        "twitter_official": False,
        "priority": "cn2",
        "network": "community X restock/promotion leads; verify before purchase",
        "focus": True,
    },
    {
        "id": "hostdare-lax-cn2",
        "provider": "HostDare",
        "region": "Los Angeles, US",
        "kind": "counted_html",
        "url": "https://bill.hostdare.com/store/premium-china-optimized-nvme-kvm",
        "fetch_url": "https://r.jina.ai/https://bill.hostdare.com/store/premium-china-optimized-nvme-kvm",
        "plan_prefixes": ["CSSD"],
        "priority": "cn2",
        "network": "CN2 GIA / CU / CM optimized",
        "focus": True,
    },
    {
        "id": "hostdare-lax-cn2-amd",
        "provider": "HostDare",
        "region": "Los Angeles, US",
        "kind": "counted_html",
        "url": "https://bill.hostdare.com/store/premium-china-optimized-amd-kvm-vps-usa",
        "fetch_url": "https://r.jina.ai/https://bill.hostdare.com/store/premium-china-optimized-amd-kvm-vps-usa",
        "plan_prefixes": ["CAMD"],
        "priority": "cn2",
        "network": "CN2 GIA / CU / CM optimized",
        "focus": True,
    },
    {
        "id": "hostdare-lax-cn2-hdd",
        "provider": "HostDare",
        "region": "Los Angeles, US",
        "kind": "counted_html",
        "url": "https://bill.hostdare.com/store/premium-china-optimized-kvm-vps",
        "fetch_url": "https://r.jina.ai/https://bill.hostdare.com/store/premium-china-optimized-kvm-vps",
        "plan_prefixes": ["CKVM"],
        "priority": "cn2",
        "network": "CN2 GIA / CU / CM optimized",
        "focus": True,
    },
    {
        "id": "bwh-lax-cn2",
        "provider": "BWH",
        "region": "Los Angeles, US",
        "kind": "bwh_json",
        "url": "https://bandwagonhost.com/vps-hosting.php",
        "fetch_url": "https://bandwagonhost.com/order/get-data",
        "tiers": ["ecommerce", "ecommerce-sla-elevated"],
        "datacenters": ["USCA_5", "USCA_6", "USCA_9"],
        "priority": "cn2",
        "network": "CN2 GIA / CTGNet / CMIN2 / CU premium",
        "focus": True,
    },
    {
        "id": "zgovps-lax-special-52",
        "provider": "ZgoVPS",
        "region": "Los Angeles, US",
        "kind": "whmcs_offer_html",
        "url": "https://clients.zgovps.com/index.php?/cart/special-offer/",
        "plan_name": "Los Angeles AMD Optimised VPS - Specials - Starter",
        "target_price": 52.0,
        "target_period": "year",
        "priority": "cn2",
        "network": "GIA / 9929 / CMIN2, China Premium Optimised",
        "focus": True,
    },
    {
        "id": "zgovps-lax-optimized-starter-18-quarterly",
        "provider": "ZgoVPS",
        "region": "Los Angeles, US",
        "kind": "whmcs_offer_html",
        "url": "https://clients.zgovps.com/index.php?/cart/los-angeles-amd-optimised-vps/",
        "plan_name": "Starter",
        "target_price": 18.0,
        "target_period": "quarter",
        "priority": "cn2",
        "network": "GIA / 9929 / CMIN2, China Premium Optimised",
        "focus": True,
    },
    {
        "id": "zgovps-hkg-special-52",
        "provider": "ZgoVPS",
        "region": "Hong Kong",
        "kind": "whmcs_offer_html",
        "url": "https://clients.zgovps.com/index.php?/cart/special-offer/",
        "plan_name": "HongKong AMD VPS - Specials - Starter",
        "target_price": 52.0,
        "target_period": "year",
        "priority": "value",
        "network": "BGP, China Optimised",
        "focus": True,
    },
    {
        "id": "dedione-lax-cmin2-1c1g10g-annual",
        "provider": "DediOne",
        "region": "Los Angeles, US",
        "kind": "dedione_html",
        "url": "https://dedione.com/store/los-angeles-kvm-vps-cmin2-cuii",
        "plan_name": "LAX.VPS.CMIN2.1C1G10G-Annual",
        "target_price": 29.99,
        "target_period": "year",
        "priority": "cn2",
        "network": "CMIN2 / AS58807 for China Mobile; CUII / AS9929 for China Unicom; no CN2",
        "focus": True,
    },
    {
        "id": "bytevirt-jp-isp-1024-monthly",
        "provider": "ByteVirt",
        "region": "Japan",
        "kind": "bytevirt_json",
        "url": "https://bytevirt.com/index.php?m=bvstore",
        "fetch_url": "https://bytevirt.com/index.php?m=bvstore&action=catalog",
        "product_id": 325,
        "plan_name": "VPS-1024-KVM-ISP-JP",
        "target_region": "JP",
        "target_line": "ISP",
        "target_tier": "isp",
        "target_subtier": "",
        "monthly_price_ceiling": 15.0,
        "priority": "value",
        "network": "Japan ISP route; China Mobile latency unverified",
        "focus": True,
    },
    {
        "id": "bytevirt-lax-cn2-gia-1024-monthly",
        "provider": "ByteVirt",
        "region": "Los Angeles, US",
        "kind": "bytevirt_json",
        "url": "https://bytevirt.com/index.php?m=bvstore",
        "fetch_url": "https://bytevirt.com/index.php?m=bvstore&action=catalog",
        "product_id": 330,
        "plan_name": "VPS-1024-KVM-CN2 GIA LA",
        "target_region": "US",
        "target_line": "China Optimized CN2 GIA",
        "target_tier": "china",
        "target_subtier": "cn2gia",
        "monthly_price_ceiling": 15.0,
        "priority": "cn2",
        "network": "Los Angeles CN2 GIA; China Mobile latency unverified",
        "focus": True,
    },
]


_SOCIAL_BRANDS: List[Dict[str, Any]] = [
    {
        "id": "dmit",
        "provider": "DMIT",
        "region": "US / Japan / Hong Kong",
        "priority": "cn2",
        "network": "community Reddit sale and restock leads; verify before purchase",
        "query": "DMIT",
        "keywords": ["dmit"],
        "sources": ["reddit"],
        "focus": True,
    },
    {
        "id": "racknerd",
        "provider": "RackNerd",
        "region": "Los Angeles, US",
        "priority": "value",
        "network": "community social sale and restock leads; verify before purchase",
        "query": "RackNerd",
        "keywords": ["racknerd", "rack nerd"],
        "sources": ["x", "reddit"],
        "focus": True,
    },
    {
        "id": "cloudcone",
        "provider": "CloudCone",
        "region": "Los Angeles, US",
        "priority": "value",
        "network": "community social sale and restock leads; verify before purchase",
        "query": "CloudCone",
        "keywords": ["cloudcone", "cloud cone"],
        "sources": ["x", "reddit"],
        "focus": True,
    },
]

SOCIAL_PROVIDERS: List[Dict[str, Any]] = []
for _brand in _SOCIAL_BRANDS:
    for _source in _brand["sources"]:
        SOCIAL_PROVIDERS.append(
            {
                "id": "%s-%s" % (_brand["id"], _source),
                "provider": _brand["provider"],
                "region": _brand["region"],
                "kind": "%s_search" % ("twitter" if _source == "x" else "reddit"),
                "url": "https://x.com/search?q=%s" % _brand["query"] if _source == "x" else "https://www.reddit.com/search/?q=%s" % _brand["query"],
                "%s_query" % ("twitter" if _source == "x" else "reddit"): _brand["query"],
                "%s_keywords" % ("twitter" if _source == "x" else "reddit"): _brand["keywords"],
                "priority": _brand["priority"],
                "network": _brand["network"],
                "focus": _brand["focus"],
            }
        )


_DISCOVERY_QUERIES = (
    ("vps-restock", "VPS restock", "value"),
    ("vps-sale", "VPS sale", "value"),
    ("cn2-vps", "CN2 VPS", "cn2"),
    ("cheap-vps", "cheap VPS", "value"),
)
DISCOVERY_PROVIDERS: List[Dict[str, Any]] = []
for _query_id, _query, _priority in _DISCOVERY_QUERIES:
    for _source in ("reddit", "x"):
        DISCOVERY_PROVIDERS.append(
            {
                "id": "vps-discovery-%s-%s" % (_source, _query_id),
                "provider": "VPS discovery",
                "region": "global",
                "kind": "%s_discovery" % ("reddit" if _source == "reddit" else "twitter"),
                "url": (
                    "https://www.reddit.com/search/?%s" % urlencode({"q": _query})
                    if _source == "reddit"
                    else "https://x.com/search?%s" % urlencode({"q": _query})
                ),
                "%s_query" % ("reddit" if _source == "reddit" else "twitter"): _query,
                "priority": _priority,
                "network": "community discovery leads; verify before purchase",
                "focus": True,
            }
        )


_EXA_DISCOVERY_QUERIES = (
    (
        "vps",
        "recent VPS restocks or sales published in the last three days, with exact price, location, configuration, or availability",
        "value",
    ),
    (
        "cn2-vps",
        "recent CN2 CN2 GIA CMIN2 or three-network optimized VPS restocks or sales published in the last three days, with exact price and availability",
        "cn2",
    ),
)
EXA_DISCOVERY_PROVIDERS: List[Dict[str, Any]] = []
for _query_id, _query, _priority in _EXA_DISCOVERY_QUERIES:
    EXA_DISCOVERY_PROVIDERS.append(
        {
            "id": "vps-discovery-exa-%s" % _query_id,
            "provider": "VPS discovery",
            "region": "global",
            "kind": "exa_discovery",
            "url": "https://exa.ai/",
            "fetch_url": "https://mcp.exa.ai/mcp",
            "exa_query": _query,
            "priority": _priority,
            "network": "web discovery leads; verify before purchase",
            "focus": True,
        }
    )


def fetch(url: str, timeout: int = 20) -> Tuple[int, str]:
    request = Request(url, headers={"User-Agent": "vps-stock-opencli/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return int(exc.code), body
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(str(exc)) from exc


def _base_result(provider: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": provider["id"],
        "provider": provider["provider"],
        "region": provider["region"],
        "priority": provider["priority"],
        "network": provider["network"],
        "source": provider["url"],
        "checked_via": provider.get("fetch_url", provider["url"]),
        "status": "unknown",
        "confidence": "none",
        "plans": [],
        "reason": "",
        "checked_at": int(time.time()),
    }


_COUNTED_PLAN = re.compile(
    r"(?P<plan>[A-Za-z][A-Za-z0-9._-]{2,64})\s+(?P<count>\d+)\s+"
    r"(?P<label>Available|Disponible|可用|Dostupne|Saadaval)",
    re.IGNORECASE,
)
_NOVIXLINK_PLAN = re.compile(r"(?m)^###\s+(?P<plan>LAX-[^\n]+)\s*$")
_NOVIXLINK_CAD_PRICE = re.compile(r"\$\s*(?P<amount>\d+(?:\.\d+)?)\s*CAD\b", re.IGNORECASE)
_NOVIXLINK_USD_PRICE = re.compile(r"~\s*\$\s*(?P<amount>\d+(?:\.\d+)?)\s*USD\b", re.IGNORECASE)
_YT_NET_PLAN = re.compile(r"(?m)^###\s+(?P<plan>US\.LAX\.[A-Z])\s*$")
_YT_NET_MONTHLY_PRICE = re.compile(r"¥\s*(?P<amount>\d+(?:\.\d+)?)\s*/\s*月")
_BYTEVIRT_PRICE_DISPLAY = re.compile(
    r"^\s*(?P<symbol>[$€£¥])\s*(?P<amount>\d+(?:\.\d+)?)\s+(?P<currency>[A-Z]{3})\s*$"
)
_BYTEVIRT_SYMBOL_CURRENCIES = {
    "$": {"USD", "CAD", "AUD", "NZD", "SGD", "HKD"},
    "€": {"EUR"},
    "£": {"GBP"},
    "¥": {"CNY", "JPY"},
}

_TWITTER_POSITIVE = ("coupon", "sale", "discount", "promo", "restock", "in stock", "available", "优惠", "折扣", "优惠码", "补货", "有货", "上架", "开售")
_TWITTER_NEGATIVE = ("out of stock", "sold out", "unavailable", "无货", "缺货", "断货", "售罄", "抢空")
_SOCIAL_AD_TERMS = (
    "affiliate", "referral", "invite code", "invite link", "coupon code", "promo code", "discount code",
    "邀请码", "优惠码", "推广", "推广链接", "传送门", "购买链接", "充值", "返利", "返现", "交流群",
)
SOCIAL_LOOKBACK_DAYS = 3

_DISCOVERY_SIGNAL_TERMS = _TWITTER_POSITIVE + ("deal", "offer", "低价", "特价")
_DISCOVERY_NOISE_TERMS = (
    "referral", "affiliate", "invite code", "invite link", "邀请码", "返利", "推广链接",
    "传送门", "闭眼冲", "购买链接", "推广",
)
_DISCOVERY_OFF_TOPIC_TERMS = (
    "forex", "copy trading", "serverless", "lambda", "cloud functions", "crypto", "blockchain",
    "robinhood chain", "tokenized stocks", "email scraper", "lead generation", "cold outreach",
)
_DISCOVERY_KNOWN_PROVIDER_TERMS = (
    "dmit", "bandwagonhost", "搬瓦工", "racknerd", "cloudcone", "buyvm", "greencloud", "hostdare", "zgovps",
)
_DISCOVERY_VPS_CONTEXT = re.compile(r"\b(?:vps|vds|kvm|virtual private server|virtual server)\b|虚拟服务器|云服务器|云主机", re.IGNORECASE)
_DISCOVERY_NEGATED_VPS = re.compile(r"(?:no|without|无需|不需要)\s+(?:a\s+)?vps\b", re.IGNORECASE)
_DISCOVERY_ROUTE_TERMS = (
    ("CN2 GIA", ("cn2 gia",)),
    ("CN2", ("cn2",)),
    ("CTGNet", ("ctgnet",)),
    ("CMIN2", ("cmin2",)),
    ("9929", ("9929",)),
    ("China optimized", ("china optimized", "china-optimized", "中国优化")),
    ("three-network", ("three network", "three-network", "三网")),
)
_DISCOVERY_LOCATION_TERMS = (
    ("Los Angeles", ("los angeles", "la, us", "洛杉矶")),
    ("Hong Kong", ("hong kong", "香港")),
    ("New York", ("new york", "纽约")),
    ("Tokyo", ("tokyo", "东京")),
    ("Singapore", ("singapore", "新加坡")),
    ("Japan", ("japan", "日本")),
)
_DISCOVERY_RESOURCE = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:gb|tb|mb|gbit|mbps|tbps)|\d+\s*(?:v?cpu|core)|nvme|ssd|kvm|traffic|bandwidth)\b",
    re.IGNORECASE,
)
_DISCOVERY_PRICE = re.compile(
    r"(?P<currency>[$€£])?\s*(?P<amount>\d+(?:\.\d+)?)\s*"
    r"(?P<code>USD|EUR|GBP)?\s*(?:/|per\s+)?"
    r"(?P<period>month|monthly|mo|m|year|yearly|annual|annually|yr|y)\b",
    re.IGNORECASE,
)
_DISCOVERY_GENERIC_WORDS = {
    "cheap", "china", "cn2", "cn2gia", "deal", "discount", "hosting", "new",
    "offer", "provider", "restock", "sale", "server", "stock", "vds", "vps",
}


class _FrantechPackageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.plan = ""
        self.plans: List[Dict[str, Any]] = []
        self._capture_plan = False
        self._capture_qty = False
        self._capture_price = False
        self._plan_text: List[str] = []
        self._qty_text: List[str] = []
        self._price_text: List[str] = []
        self.price: Optional[Dict[str, Any]] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        classes = set(dict(attrs).get("class", "").split())
        if tag == "h3" and "package-name" in classes:
            self._capture_plan = True
            self._plan_text = []
            self.price = None
        elif tag == "div" and "package-qty" in classes:
            self._capture_qty = True
            self._qty_text = []
        elif tag == "div" and "price" in classes:
            self._capture_price = True
            self._price_text = []

    def handle_data(self, data: str) -> None:
        if self._capture_plan:
            self._plan_text.append(data)
        if self._capture_qty:
            self._qty_text.append(data)
        if self._capture_price:
            self._price_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h3" and self._capture_plan:
            self.plan = " ".join("".join(self._plan_text).split())
            self._capture_plan = False
        elif tag == "div" and self._capture_qty:
            match = re.search(r"(?P<count>\d+)\s+Available", " ".join(self._qty_text), re.IGNORECASE)
            if self.plan and match:
                count = int(match.group("count"))
                plan = {"plan": self.plan, "count": count, "available": count > 0}
                if self.price:
                    self.price["monthly_equivalent"] = self.price["amount"]
                    self.price["price_eligible"] = self.price["amount"] <= 12
                    plan["price"] = self.price
                self.plans.append(plan)
            self.plan = ""
            self._capture_qty = False
        elif tag == "div" and self._capture_price:
            raw = " ".join(" ".join(self._price_text).split())
            match = re.search(r"(?P<currency>[$€£]|[A-Z]{3})\s*(?P<amount>\d+(?:\.\d+)?)\s*(?:[A-Z]{3})?.*?/(?P<period>mo|month|yr|year)", raw, re.IGNORECASE)
            if match:
                currency = {"$": "USD", "€": "EUR", "£": "GBP"}.get(match.group("currency"), match.group("currency").upper())
                period = match.group("period").lower()
                self.price = {
                    "amount": float(match.group("amount")),
                    "currency": currency,
                    "period": "month" if period in ("mo", "month") else "year",
                }
            self._capture_price = False


def _discovery_post_text(post: Dict[str, Any], source: str) -> str:
    if source == "x":
        return str(post.get("text", ""))
    return "%s\n%s" % (post.get("title", ""), post.get("selftext", post.get("text", "")))


def _discovery_post_created_at(post: Dict[str, Any], source: str) -> Optional[float]:
    if source == "x":
        value = post.get("createdAtISO", "")
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    if source == "exa":
        value = post.get("createdAtISO", post.get("created_at", ""))
        if isinstance(value, (int, float)):
            return float(value)
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None
    try:
        return float(post.get("created_utc", 0))
    except (TypeError, ValueError):
        return None


def _discovery_provider_guess(title: str) -> str:
    tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9.-]{2,}\b", title)
    for index, token in enumerate(tokens):
        if token.lower() not in _DISCOVERY_GENERIC_WORDS and not token.isupper():
            next_token = tokens[index + 1].lower() if index + 1 < len(tokens) else ""
            if re.search(r"[A-Z].*[A-Z]", token) or next_token in {"vps", "vds", "kvm", "hosting", "server"}:
                return token
    return "未识别供应商"


def _discovery_prices(text: str) -> List[Dict[str, Any]]:
    prices = []
    for match in _DISCOVERY_PRICE.finditer(text):
        period_label = match.group("period").lower()
        is_month = period_label in ("month", "monthly", "mo", "m")
        amount = float(match.group("amount"))
        period = "month" if is_month else "year"
        monthly_equivalent = amount if is_month else round(amount / 12, 2)
        prices.append(
            {
                "amount": amount,
                "currency": {"$": "USD", "€": "EUR", "£": "GBP"}.get(match.group("currency"), match.group("code") or "USD"),
                "period": period,
                "monthly_equivalent": monthly_equivalent,
                "price_eligible": amount <= 12 if is_month else amount <= 80,
            }
        )
    return prices


def _discovery_matches(text: str, terms: Tuple[Tuple[str, Tuple[str, ...]], ...]) -> List[str]:
    normalized = text.lower()
    return [label for label, needles in terms if any(needle in normalized for needle in needles)]


def filter_discovery_posts(
    posts: Iterable[Dict[str, Any]], now: Optional[float] = None, source: str = "reddit"
) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    leads = []
    seen = set()
    for post in posts:
        if not isinstance(post, dict):
            continue
        post_id = str(post.get("id", ""))
        url = str(post.get("url", ""))
        if not post_id or post_id in seen:
            continue
        created_at = _discovery_post_created_at(post, source)
        if created_at is None or created_at < now - SOCIAL_LOOKBACK_DAYS * 24 * 60 * 60:
            continue
        text = _discovery_post_text(post, source)
        normalized = text.lower()
        if not any(term in normalized for term in _DISCOVERY_SIGNAL_TERMS):
            continue
        if not _DISCOVERY_VPS_CONTEXT.search(text) or _DISCOVERY_NEGATED_VPS.search(text):
            continue
        if any(term in normalized for term in _DISCOVERY_OFF_TOPIC_TERMS):
            continue
        if any(term in normalized for term in _SOCIAL_AD_TERMS):
            continue
        if any(term in normalized for term in _DISCOVERY_KNOWN_PROVIDER_TERMS):
            continue
        if any(term in normalized for term in _TWITTER_NEGATIVE):
            continue

        prices = _discovery_prices(text)
        routes = _discovery_matches(text, _DISCOVERY_ROUTE_TERMS)
        locations = _discovery_matches(text, _DISCOVERY_LOCATION_TERMS)
        resources = sorted(set(match.group(0) for match in _DISCOVERY_RESOURCE.finditer(text)), key=str.lower)
        title = str(post.get("title", "")) or text[:160]
        provider = _discovery_provider_guess(title)
        noise = [term for term in _DISCOVERY_NOISE_TERMS if term in normalized]
        concrete = bool(prices or routes or locations or resources)
        if not concrete or (prices and not any(price["price_eligible"] for price in prices)):
            continue
        if provider == "未识别供应商" and not (routes or locations or resources):
            continue
        if noise and not prices:
            continue

        score = 1 + (2 if prices else 0) + (2 if routes else 0) + (1 if locations else 0) + (1 if resources else 0)
        if score < 3:
            continue
        seen.add(post_id)
        author = post.get("author", "")
        if isinstance(author, dict):
            author = author.get("screenName", "")
        if source == "x" and not url:
            url = "https://x.com/%s/status/%s" % (author, post_id)
        leads.append(
            {
                "id": "%s:%s" % (source, post_id),
                "label": "待官网复核线索",
                "provider": provider,
                "author": str(author),
                "created_at": post.get("createdAtISO", int(created_at)),
                "title": title[:300],
                "text": text[:500],
                "url": url,
                "prices": prices,
                "evidence": {
                    "routes": routes,
                    "locations": locations,
                    "resources": resources,
                    "signals": [term for term in _DISCOVERY_SIGNAL_TERMS if term in normalized],
                },
                "score": score,
                "reason": "近期讨论包含库存/交易信号和具体价格、线路、地区或配置证据；待官网复核",
            }
        )
    return leads[:10]


def check_frantech_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    parser = _FrantechPackageParser()
    parser.feed(text)
    prefixes = tuple(x.lower() for x in provider.get("plan_prefixes", []))
    result["plans"] = [
        plan for plan in parser.plans
        if not prefixes or plan["plan"].lower().startswith(prefixes)
    ]
    if result["plans"]:
        result["status"] = "available" if any(x["available"] for x in result["plans"]) else "out_of_stock"
        result["confidence"] = "high"
        result["reason"] = "public FranTech cart page exposes per-plan inventory counts"
    else:
        result["status"] = "unknown"
        result["reason"] = "public FranTech cart page has no matching inventory count"
    return result


def check_counted_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    prefixes = tuple(x.lower() for x in provider.get("plan_prefixes", []))
    matches = []
    for match in _COUNTED_PLAN.finditer(re.sub(r"\s+", " ", text)):
        plan = match.group("plan").strip()
        if prefixes and not plan.lower().startswith(prefixes):
            continue
        count = int(match.group("count"))
        matches.append({"plan": plan, "count": count, "available": count > 0})
    result["plans"] = matches
    if matches:
        result["status"] = "available" if any(x["available"] for x in matches) else "out_of_stock"
        result["confidence"] = "high"
        result["reason"] = "public page exposes per-plan inventory counts"
    else:
        result["status"] = "unknown"
        result["reason"] = "public page has no matching inventory count"
    return result


def check_novixlink_markdown(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    plans = []
    headings = list(_NOVIXLINK_PLAN.finditer(text))
    for index, heading in enumerate(headings):
        section_end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        section = text[heading.end() : section_end]
        cad_match = _NOVIXLINK_CAD_PRICE.search(section)
        if not cad_match:
            continue
        usd_match = _NOVIXLINK_USD_PRICE.search(section)
        cad_amount = float(cad_match.group("amount"))
        usd_amount = float(usd_match.group("amount")) if usd_match else None
        monthly_equivalent = usd_amount if usd_amount is not None else cad_amount
        price = {
            "amount": cad_amount,
            "currency": "CAD",
            "period": "month",
            "monthly_equivalent": monthly_equivalent,
            "price_eligible": monthly_equivalent <= 12,
        }
        if usd_amount is not None:
            price["monthly_equivalent_currency"] = "USD"
        product_match = re.search(r"\]\((https?://[^)]+/store/[^)]+)\)", section)
        product_url = product_match.group(1) if product_match else None
        if product_url and product_url.startswith("http://novixlink.com/"):
            product_url = "https://novixlink.com/" + product_url.split("http://novixlink.com/", 1)[1]
        sold_out = bool(re.search(r"全部售罄|out of stock|sold out|unavailable", section, re.IGNORECASE))
        order_signal = bool(re.search(r"立即购买|order now|add to cart", section, re.IGNORECASE))
        plans.append(
            {
                "plan": heading.group("plan").strip(),
                "price": price,
                "product_url": product_url,
                "available": order_signal and not sold_out,
            }
        )

    result["plans"] = plans
    if not plans:
        result["status"] = "unknown"
        result["reason"] = "NovixLink page has no matching plan price or order state"
    elif any(plan["available"] for plan in plans):
        result["status"] = "available"
        result["confidence"] = "high"
        result["reason"] = "official NovixLink page exposes per-plan price and order or sold-out state"
    else:
        result["status"] = "out_of_stock"
        result["confidence"] = "high"
        result["reason"] = "official NovixLink page marks all parsed plans sold out"
    return result


def check_zorocloud_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    target_name = provider["plan_name"]
    target_price = float(provider["target_price"])
    headings = list(re.finditer(r'<h3\b[^>]*class=["\']package-title["\'][^>]*>\s*([^<]+?)\s*</h3>', text, re.IGNORECASE))
    target_heading = next((heading for heading in headings if heading.group(1).strip() == target_name), None)
    if target_heading is None:
        result["reason"] = "official ZoroCloud page has no matching target plan"
        return result

    section_start = text.rfind('<div class="package', 0, target_heading.start())
    next_column = text.find('<div class="col">', target_heading.end())
    section = text[section_start : next_column if next_column != -1 else len(text)]
    price_match = re.search(r"¥\s*(?P<amount>\d+(?:\.\d+)?)\s*CNY", section, re.IGNORECASE)
    count_match = re.search(r"(?P<count>\d+)\s*可用", section)
    if not price_match:
        result["reason"] = "official ZoroCloud target plan exposes no parseable price"
        return result
    if float(price_match.group("amount")) != target_price:
        result["status"] = "offer_changed"
        result["reason"] = "official ZoroCloud page has the target plan but not the configured price"
        return result

    button_match = re.search(r"<a\b(?P<attrs>[^>]*)>\s*立即购买\s*</a>", section, re.IGNORECASE | re.DOTALL)
    sold_out = bool(re.search(r"缺货|售罄|out of stock|sold out|unavailable", section, re.IGNORECASE))
    if not count_match and not button_match:
        result["reason"] = "official ZoroCloud page exposes the target plan and price but no inventory or order action"
        return result

    count = int(count_match.group("count")) if count_match else None
    button_disabled = bool(button_match and re.search(r"\bdisabled\b", button_match.group("attrs"), re.IGNORECASE))
    available = (
        count > 0 and not button_disabled and not sold_out
        if count is not None
        else bool(button_match) and not button_disabled and not sold_out
    )
    result["plans"] = [
        {
            "plan": target_name,
            "product_url": provider["url"],
            "price": {
                "amount": target_price,
                "currency": provider.get("target_currency", "CNY"),
                "period": provider.get("target_period", "month"),
                "monthly_equivalent": target_price,
                "price_eligible": None,
            },
            "count": count,
            "available": available,
        }
    ]
    result["status"] = "available" if available else "out_of_stock"
    result["confidence"] = "high" if count is not None else "medium"
    result["reason"] = (
        "official ZoroCloud page exposes target plan price, inventory count, and order state"
        if count is not None
        else "official ZoroCloud page exposes the target price and order action; numeric inventory is not published"
    )
    return result


def check_colocrossing_markdown(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    plan_name = provider["plan_name"]
    target_price = float(provider["target_price"])
    plan_match = plan_name.lower() in text.lower()
    monthly_prices = []
    for match in re.finditer(
        r"(?:Monthly\s+\$\s*(?P<amount>\d+(?:\.\d+)?)\s*USD|"
        r"\$\s*(?P<amount_after>\d+(?:\.\d+)?)\s*USD\s+Monthly)",
        text,
        re.IGNORECASE,
    ):
        amount = match.group("amount") or match.group("amount_after")
        monthly_prices.append(float(amount))
    price_match = any(amount == target_price for amount in monthly_prices)
    normalized = re.sub(r"\s+", " ", text).lower()
    sold_out = bool(re.search(r"out of stock|sold out|unavailable|product not found", normalized))
    order_signal = bool(re.search(r"\bcontinue\b|add to cart", normalized))

    if plan_match and price_match:
        result["plans"] = [
            {
                "plan": plan_name,
                "product_url": provider["url"],
                "price": {
                    "amount": target_price,
                    "currency": "USD",
                    "period": "month",
                    "monthly_equivalent": target_price,
                    "price_eligible": target_price <= 12,
                },
                "available": order_signal and not sold_out,
            }
        ]

    if not result["plans"]:
        result["status"] = "unknown"
        result["reason"] = "official ColoCrossing configuration page has no matching plan and monthly price"
    elif sold_out:
        result["status"] = "out_of_stock"
        result["confidence"] = "medium"
        result["reason"] = "official ColoCrossing configuration page marks the target plan unavailable"
    elif order_signal:
        result["status"] = "available"
        result["confidence"] = "medium"
        result["reason"] = "official ColoCrossing page exposes the target price and configuration action; inventory and location may still change"
    else:
        result["status"] = "catalog_only"
        result["confidence"] = "low"
        result["reason"] = "official ColoCrossing page exposes the target plan and price but no configuration action"
    return result


def check_yt_net_markdown(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    target_name = provider["plan_name"]
    target_price = float(provider["target_price"])
    headings = list(_YT_NET_PLAN.finditer(text))
    target_heading = next((heading for heading in headings if heading.group("plan") == target_name), None)
    if target_heading is None:
        result["reason"] = "official YT.NET deployment page has no matching target plan"
        return result

    heading_index = headings.index(target_heading)
    section_end = headings[heading_index + 1].start() if heading_index + 1 < len(headings) else len(text)
    section = text[target_heading.end() : section_end]
    prices = [float(match.group("amount")) for match in _YT_NET_MONTHLY_PRICE.finditer(section)]
    if not prices:
        result["reason"] = "official YT.NET target plan exposes no parseable CNY monthly price"
        return result
    if target_price not in prices:
        result["status"] = "offer_changed"
        result["observed_prices"] = prices
        result["reason"] = "official YT.NET target plan no longer exposes the configured CNY monthly price"
        return result

    sold_out = bool(re.search(r"缺货|售罄|out of stock|sold out|unavailable", section, re.IGNORECASE))
    result["plans"] = [
        {
            "plan": target_name,
            "product_url": provider["url"],
            "price": {
                "amount": target_price,
                "currency": provider.get("target_currency", "CNY"),
                "period": provider.get("target_period", "month"),
                "monthly_equivalent": target_price,
                "price_eligible": None,
            },
            "available": not sold_out,
        }
    ]
    result["status"] = "out_of_stock" if sold_out else "available"
    result["confidence"] = "medium"
    result["reason"] = (
        "official YT.NET deployment page marks the target plan sold out"
        if sold_out
        else "official YT.NET deployment page exposes the target CNY price without a sold-out label; no numeric inventory count"
    )
    return result


def check_bwh_json(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    try:
        payload = json.loads(text)
        products = payload["products"]
    except (ValueError, TypeError, KeyError) as exc:
        result["status"] = "unknown"
        result["reason"] = "cannot parse BWH public order data: %s" % exc
        return result

    target_tiers = set(provider.get("tiers", []))
    target_datacenters = set(provider.get("datacenters", []))
    matches = []
    for product in products:
        if not isinstance(product, dict):
            continue
        if target_tiers and not target_tiers.intersection(product.get("tiers", [])):
            continue
        offered_datacenters = product.get("datacenters", {})
        if not isinstance(offered_datacenters, dict):
            continue
        matched_datacenters = sorted(target_datacenters.intersection(offered_datacenters))
        if not matched_datacenters:
            continue
        prices = product.get("prices", [])
        parsed_prices = []
        for price in prices:
            if not isinstance(price, dict) or not price.get("period") or price.get("cents") is None:
                continue
            amount = float(price["cents"]) / 100
            period = str(price["period"])
            months = {"Monthly": 1, "Quarterly": 3, "Semi-Annually": 6, "Annually": 12}.get(period)
            monthly_equivalent = round(amount / months, 2) if months else None
            parsed_prices.append(
                {
                    "amount": amount,
                    "currency": price.get("currency", "USD"),
                    "period": period,
                    "monthly_equivalent": monthly_equivalent,
                    "price_eligible": bool(
                        monthly_equivalent is not None
                        and (monthly_equivalent <= 12 or (period == "Annually" and amount <= 80))
                    ),
                }
            )
        billing_cycles = [price["period"] for price in parsed_prices]
        available = not bool(product.get("outOfStock", True))
        matches.append(
            {
                "plan": str(product.get("name", product.get("id", "unknown"))),
                "product_id": product.get("id"),
                "datacenters": matched_datacenters,
                "billing_cycles": billing_cycles,
                "prices": parsed_prices,
                "available": available,
            }
        )

    result["plans"] = matches
    if not matches:
        result["status"] = "unknown"
        result["reason"] = "public BWH order data has no matching Los Angeles CN2 product"
    elif any(plan["available"] for plan in matches):
        result["status"] = "available"
        result["confidence"] = "high"
        result["reason"] = "public BWH order data exposes matching datacenters and product outOfStock state"
    else:
        result["status"] = "out_of_stock"
        result["confidence"] = "high"
        result["reason"] = "public BWH order data marks all matching products out of stock"
    return result


def check_bytevirt_json(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    cycle = provider.get("billing_cycle", "monthly")
    period = bytevirt_source.CYCLE_PERIODS[cycle]
    if "term_price_ceiling" in provider:
        ceiling = provider["term_price_ceiling"]
    else:
        ceiling = provider["annual_price_ceiling"] if cycle == "annually" else provider["monthly_price_ceiling"]
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    try:
        catalog = json.loads(text)
    except (TypeError, ValueError):
        catalog = None
    products = catalog.get("public_vps") if isinstance(catalog, dict) else None
    if not isinstance(products, list):
        result["reason"] = "ByteVirt catalog response has an unexpected schema"
        return result

    matches = [
        product for product in products
        if isinstance(product, dict) and product.get("pid") == provider["product_id"]
    ]
    if len(matches) != 1:
        result["reason"] = "target ByteVirt product is missing or ambiguous in the public catalog"
        return result

    product = matches[0]
    if (
        product.get("name") != provider["plan_name"]
        or product.get("region") != provider["target_region"]
        or product.get("line") != provider["target_line"]
        or product.get("tier") != provider["target_tier"]
        or product.get("subtier") != provider["target_subtier"]
    ):
        result["reason"] = "ByteVirt target product identity or route does not match the configured offer"
        return result

    stock = product.get("stock")
    spec = product.get("spec")
    prices = product.get("prices")
    if not isinstance(stock, dict) or not isinstance(spec, dict) or not isinstance(prices, list):
        result["reason"] = "ByteVirt target product has an unexpected stock, spec, or price schema"
        return result
    if not isinstance(stock.get("available"), bool) or spec.get("ipv4") != "1":
        result["reason"] = "ByteVirt stock flag or dedicated IPv4 field is missing or invalid"
        return result

    quantity = stock.get("qty")
    if quantity is not None and (
        isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0
    ):
        result["reason"] = "ByteVirt inventory quantity is invalid"
        return result
    stock_conflicts_with_quantity = (
        quantity == 0 and stock["available"]
    ) or (
        quantity is not None and quantity > 0 and not stock["available"]
    )
    if stock_conflicts_with_quantity:
        result["reason"] = "ByteVirt stock flag conflicts with its published quantity"
        return result

    if not prices or any(
        not isinstance(price, dict)
        or not isinstance(price.get("cycle"), str)
        or not price["cycle"]
        for price in prices
    ):
        result["reason"] = "ByteVirt target product has an invalid price-cycle list"
        return result

    matching_prices = [price for price in prices if price["cycle"] == cycle]
    if not matching_prices:
        result["status"] = "offer_changed"
        result["confidence"] = "high"
        result["plans"] = [
            {
                "plan": product["name"],
                "product_id": product["pid"],
                "available": False,
                "count": quantity,
                "price": None,
            }
        ]
        result["reason"] = f"ByteVirt target offer no longer publishes the {cycle} billing cycle"
        return result
    if len(matching_prices) != 1:
        result["reason"] = f"ByteVirt target does not publish exactly one {cycle} price"
        return result
    offer = matching_prices[0]
    amount = offer.get("amount")
    display = offer.get("display")
    display_match = _BYTEVIRT_PRICE_DISPLAY.fullmatch(display) if isinstance(display, str) else None
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount <= 0
        or display_match is None
    ):
        result["reason"] = f"ByteVirt {cycle} price amount or display is missing or invalid"
        return result

    try:
        amount_decimal = Decimal(str(amount))
        display_amount = Decimal(display_match.group("amount"))
    except InvalidOperation:
        result["reason"] = f"ByteVirt {cycle} price amount or display is invalid"
        return result

    display_currency = display_match.group("currency")
    declared_currency = offer.get("currency")
    symbol = display_match.group("symbol")
    if (
        amount_decimal != display_amount
        or display_currency not in _BYTEVIRT_SYMBOL_CURRENCIES.get(symbol, set())
        or declared_currency is not None and declared_currency != display_currency
    ):
        result["reason"] = f"ByteVirt {cycle} price amount, display, and currency fields conflict"
        return result

    price_eligible = (
        display_currency == "USD"
        and amount <= ceiling
    )
    available = stock["available"] and price_eligible
    plan = {
        "plan": product["name"],
        "product_id": product["pid"],
        "available": available,
        "count": quantity,
        "price": {
            "amount": amount,
            "currency": display_currency,
            "period": period,
            "price_eligible": price_eligible,
        },
        "spec": {
            key: spec.get(key)
            for key in ("vcpu", "ram", "disk", "traffic", "port", "ipv4", "virt")
        },
    }
    result["plans"] = [plan]
    result["confidence"] = "high"
    if display_currency != "USD":
        result["status"] = "offer_changed"
        result["reason"] = f"ByteVirt {cycle} offer is displayed in {display_currency}, not USD"
    elif not price_eligible:
        result["status"] = "offer_changed"
        result["reason"] = f"{cycle} USD price exceeds the configured ${ceiling:.2f} ceiling"
    elif stock["available"]:
        result["status"] = "available"
        result["reason"] = f"official public catalog marks the matching {cycle} offer as available"
    else:
        result["status"] = "out_of_stock"
        result["reason"] = f"official public catalog marks the matching {cycle} offer out of stock"
    return result


def check_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    normalized = re.sub(r"\s+", " ", text).lower()
    if provider.get("stock_signal") == "catalog":
        result["status"] = "catalog_only"
        result["confidence"] = "low"
        result["reason"] = "catalog page is reachable; checkout inventory is not exposed publicly"
        return result
    out_count = len(re.findall(r"out of stock|sold out|unavailable", normalized))
    order_count = len(re.findall(r"order now|order this package|deploy server|add to cart", normalized))
    if out_count and out_count >= order_count:
        result["status"] = "out_of_stock"
        result["confidence"] = "medium"
        result["reason"] = "public page contains no stronger order signal"
    elif order_count:
        result["status"] = "available"
        result["confidence"] = "medium"
        result["reason"] = "public page exposes an order/provision action; inventory may still change at checkout"
    else:
        result["status"] = "catalog_only"
        result["confidence"] = "low"
        result["reason"] = "product page is reachable but does not expose inventory"
    return result


def check_dedione_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    target_name = provider["plan_name"]
    target_price = float(provider["target_price"])
    matches = []
    for section in re.split(r"(?=<div\b[^>]*class=[\"']package[\"'])", text, flags=re.IGNORECASE):
        name_match = re.search(r"<h3\b[^>]*class=[\"'][^\"']*\bpackage-title\b[^\"']*[\"'][^>]*>(.*?)</h3>", section, re.IGNORECASE | re.DOTALL)
        if not name_match:
            continue
        plan_name = _html_text(name_match.group(1))
        if plan_name != target_name:
            continue
        price_match = re.search(r"<div\b[^>]*class=[\"'][^\"']*\bprice-amount\b[^\"']*[\"'][^>]*>\s*([$€£])\s*(\d+(?:\.\d+)?)\s*([A-Z]{3})?", section, re.IGNORECASE | re.DOTALL)
        cycle_match = re.search(r"<div\b[^>]*class=[\"'][^\"']*\bprice-cycle\b[^\"']*[\"'][^>]*>\s*(Monthly|Quarterly|Semi-Annually|Annually|Yearly)", section, re.IGNORECASE | re.DOTALL)
        if not (price_match and cycle_match):
            continue
        amount = float(price_match.group(2))
        period_label = cycle_match.group(1).lower()
        period = "month" if period_label == "monthly" else "year"
        if amount != target_price or (provider.get("target_period") and period != provider["target_period"]):
            continue
        button_match = re.search(r"<a\b[^>]*class=[\"'][^\"']*\bbtn-order-now\b[^\"']*[\"'][^>]*>(.*?)</a>", section, re.IGNORECASE | re.DOTALL)
        section_text = _html_text(section).lower()
        available = bool(button_match) and not bool(re.search(r"out of stock|sold out|unavailable|not available", section_text))
        monthly_equivalent = amount if period == "month" else round(amount / 12, 2)
        matches.append(
            {
                "plan": plan_name,
                "price": {
                    "amount": amount,
                    "currency": {"$": "USD", "€": "EUR", "£": "GBP"}.get(price_match.group(1), price_match.group(3) or "USD"),
                    "period": period,
                    "monthly_equivalent": monthly_equivalent,
                    "price_eligible": amount <= 80 if period == "year" else monthly_equivalent <= 12,
                },
                "available": available,
            }
        )

    result["plans"] = matches
    if not matches:
        result["status"] = "unknown"
        result["reason"] = "official DediOne page has no matching product name, price, and billing cycle"
    elif any(plan["available"] for plan in matches):
        result["status"] = "available"
        result["confidence"] = "medium"
        result["reason"] = "official DediOne product card exposes an order action; checkout inventory may still change"
    else:
        result["status"] = "out_of_stock"
        result["confidence"] = "medium"
        result["reason"] = "official DediOne product card has no enabled order action"
    return result


def _html_text(value: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", value)).split())


def check_whmcs_offer_html(provider: Dict[str, Any], status_code: int, text: str) -> Dict[str, Any]:
    result = _base_result(provider)
    if status_code in (401, 403, 429):
        result["status"] = "blocked"
        result["reason"] = "provider anti-bot or rate-limit response (HTTP %s)" % status_code
        return result
    if status_code >= 400:
        result["status"] = "unreachable"
        result["reason"] = "HTTP %s" % status_code
        return result

    matches = []
    for form in re.findall(r"<form\b[^>]*>(.*?)</form>", text, re.IGNORECASE | re.DOTALL):
        name_match = re.search(r"<strong\b[^>]*>(.*?)</strong>", form, re.IGNORECASE | re.DOTALL)
        id_match = re.search(r"<input\b[^>]*name=[\"']id[\"'][^>]*value=[\"'](\d+)[\"']", form, re.IGNORECASE)
        option_match = re.search(
            r"<option\b[^>]*>\s*([$€£])\s*(\d+(?:\.\d+)?)\s*([A-Z]{3})?\s*(Monthly|Quarterly|Annually|Yearly)\s*</option>",
            form,
            re.IGNORECASE,
        )
        button_match = re.search(r"<button\b([^>]*)>(.*?)</button>", form, re.IGNORECASE | re.DOTALL)
        if not (name_match and option_match and button_match):
            continue

        plan_name = _html_text(name_match.group(1))
        amount = float(option_match.group(2))
        period_label = option_match.group(4).lower()
        period = {
            "monthly": "month",
            "quarterly": "quarter",
            "annually": "year",
            "yearly": "year",
        }[period_label]
        if provider.get("plan_name") and plan_name != provider["plan_name"]:
            continue
        if provider.get("target_price") is not None and amount != float(provider["target_price"]):
            continue
        if provider.get("target_period") and period != provider["target_period"]:
            continue

        button_attrs = button_match.group(1).lower()
        button_text = _html_text(button_match.group(2)).lower()
        available = "disabled" not in button_attrs and "out of stock" not in button_text
        symbol = option_match.group(1)
        symbol_currency = {"$": "USD", "€": "EUR", "£": "GBP"}[symbol]
        currency = (option_match.group(3) or symbol_currency).upper()
        if symbol != "$" and currency != symbol_currency:
            continue
        billing_months = {"month": 1, "quarter": 3, "year": 12}[period]
        monthly_equivalent = round(amount / billing_months, 2)
        price = {
            "amount": amount,
            "currency": currency,
            "period": period,
            "monthly_equivalent": monthly_equivalent,
            "price_eligible": amount <= 80 if period == "year" else monthly_equivalent <= 12,
        }
        matches.append(
            {
                "plan": plan_name,
                "product_id": int(id_match.group(1)) if id_match else None,
                "price": price,
                "available": available,
            }
        )

    result["plans"] = matches
    if not matches:
        result["status"] = "unknown"
        result["reason"] = "official WHMCS offer page has no matching plan and billing price"
    elif any(plan["available"] for plan in matches):
        result["status"] = "available"
        result["confidence"] = "high"
        result["reason"] = "official WHMCS offer page exposes an enabled order action"
    else:
        result["status"] = "out_of_stock"
        result["confidence"] = "high"
        result["reason"] = "official WHMCS offer page marks the matching plan out of stock"
    return result


def check_twitter(provider: Dict[str, Any], timeout: int = 20, since: Optional[str] = None) -> Dict[str, Any]:
    result = _base_result(provider)
    since = since or (date.today() - timedelta(days=SOCIAL_LOOKBACK_DAYS)).isoformat()
    query = provider.get("twitter_query", "")
    if provider.get("twitter_from"):
        query = "from:%s %s" % (provider["twitter_from"], query)
    try:
        tweets = _search_twitter(query, since, timeout)
    except RuntimeError as exc:
        result["status"] = "unreachable"
        result["reason"] = "Twitter/X check failed: %s" % exc
        return result

    leads = []
    for tweet in tweets:
        if not isinstance(tweet, dict):
            continue
        text = str(tweet.get("text", ""))
        normalized = text.lower()
        if not any(keyword in normalized for keyword in provider.get("twitter_keywords", [])):
            continue
        if not any(term in normalized for term in _TWITTER_POSITIVE):
            continue
        if any(term in normalized for term in _TWITTER_NEGATIVE):
            continue
        if any(term in normalized for term in _SOCIAL_AD_TERMS):
            continue
        author = tweet.get("author", {})
        screen_name = str(author.get("screenName", ""))
        tweet_id = str(tweet.get("id", ""))
        if not screen_name or not tweet_id:
            continue
        leads.append(
            {
                "id": "x:%s" % tweet_id,
                "author": screen_name,
                "created_at": tweet.get("createdAtISO", ""),
                "text": text[:500],
                "url": "https://x.com/%s/status/%s" % (screen_name, tweet_id),
            }
        )
    result["posts"] = leads[:10]
    result["status"] = "lead" if leads else "no_recent_signal"
    result["confidence"] = "medium" if provider.get("twitter_official") else "low"
    if leads:
        origin = "official" if provider.get("twitter_official") else "community"
        result["reason"] = "%s X posts mention a current sale or restock; verify before purchase" % origin
    else:
        result["reason"] = "no recent X sale or restock signal"
    return result


def _reddit_http_search(provider: Dict[str, Any], timeout: int) -> List[Dict[str, Any]]:
    query = urlencode(
        {
            "q": provider["reddit_query"],
            "sort": "new",
            "t": "month",
            "limit": "30",
            "raw_json": "1",
        }
    )
    status_code, text = fetch("https://www.reddit.com/search.json?%s" % query, timeout=timeout)
    if status_code >= 400:
        raise RuntimeError("HTTP %s" % status_code)
    payload = json.loads(text)
    if isinstance(payload, list):
        return payload
    children = payload.get("data", {}).get("children", [])
    if not isinstance(children, list):
        raise ValueError("Reddit JSON has no post list")
    return [child.get("data", {}) for child in children if isinstance(child, dict)]


def _reddit_rss_search(provider: Dict[str, Any], timeout: int) -> List[Dict[str, Any]]:
    query = urlencode(
        {
            "q": provider["reddit_query"],
            "sort": "new",
            "t": "month",
            "limit": "30",
        }
    )
    status_code, text = fetch("https://www.reddit.com/search.rss?%s" % query, timeout=timeout)
    if status_code >= 400:
        raise RuntimeError("HTTP %s" % status_code)
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise ValueError("Reddit RSS returned invalid XML") from exc

    atom = "{http://www.w3.org/2005/Atom}"
    posts = []
    for entry in root.findall("%sentry" % atom):
        raw_id = entry.findtext("%sid" % atom, default="")
        if not raw_id.startswith("t3_"):
            continue
        updated = entry.findtext("%supdated" % atom, default="")
        try:
            created_utc = datetime.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            continue
        link = entry.find("%slink" % atom)
        author = entry.find("%sauthor" % atom)
        content = entry.findtext("%scontent" % atom, default="")
        posts.append(
            {
                "id": raw_id[3:],
                "title": entry.findtext("%stitle" % atom, default=""),
                "selftext": re.sub(r"<[^>]+>", " ", unescape(content)),
                "author": author.findtext("%sname" % atom, default="") if author is not None else "",
                "created_utc": created_utc,
                "url": link.get("href", "") if link is not None else "",
            }
        )
    return posts


def _terminate_process_group(process: subprocess.Popen) -> None:
    if os.name == "nt":
        process.kill()
        process.wait()
        return

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def _run_reddit_opencli(command: List[str], timeout: float, env: Dict[str, str]) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=os.name != "nt",
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_group(process)
        raise RuntimeError("Reddit OpenCLI timed out after %.1fs" % timeout) from exc
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _run_twitter_opencli(command: List[str], timeout: float, env: Dict[str, str]) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=os.name != "nt",
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_group(process)
        raise RuntimeError("Twitter OpenCLI timed out after %.1fs" % timeout) from exc
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _run_exa(command: List[str], timeout: float, env: Dict[str, str]) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=os.name != "nt",
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_group(process)
        raise RuntimeError("Exa mcporter timed out after %.1fs" % timeout) from exc
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _parse_exa_results(stdout: str) -> List[Dict[str, Any]]:
    try:
        payload = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise ValueError("Exa returned invalid JSON") from exc

    content = payload.get("content", []) if isinstance(payload, dict) else []
    texts = [
        item.get("text", "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text" and item.get("text")
    ]
    if not texts:
        raise ValueError("Exa response has no text results")

    posts = []
    for block in "\n".join(texts).split("\n---\n"):
        fields: Dict[str, str] = {}
        highlights: List[str] = []
        in_highlights = False
        for line in block.splitlines():
            if line.startswith("Title:"):
                fields["title"] = line[len("Title:") :].strip()
                in_highlights = False
            elif line.startswith("URL:"):
                fields["url"] = line[len("URL:") :].strip()
                in_highlights = False
            elif line.startswith("Published:"):
                fields["published"] = line[len("Published:") :].strip()
                in_highlights = False
            elif line.startswith("Author:"):
                fields["author"] = line[len("Author:") :].strip()
                in_highlights = False
            elif line.startswith("Highlights:"):
                in_highlights = True
            elif in_highlights:
                highlights.append(line)

        title = fields.get("title", "")
        url = fields.get("url", "")
        published = fields.get("published", "")
        if not title or not url or not published or published == "N/A":
            continue
        try:
            datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            continue
        posts.append(
            {
                "id": hashlib.sha1(url.encode("utf-8")).hexdigest()[:16],
                "title": title,
                "text": "\n".join(highlights).strip(),
                "author": fields.get("author", ""),
                "createdAtISO": published,
                "url": url,
            }
        )
    return posts


def _search_exa(query: str, timeout: int) -> List[Dict[str, Any]]:
    command = [
        "mcporter",
        "call",
        "exa.web_search_exa",
        "--args",
        json.dumps({"query": query, "numResults": 10}, ensure_ascii=False),
        "--output",
        "json",
        "--timeout",
        str(max(1000, int(timeout * 1000))),
    ]
    completed = _run_exa(command, timeout, _external_command_env())
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "mcporter exited with status %s" % completed.returncode)
    return _parse_exa_results(completed.stdout)


def _twitter_timestamp_to_iso(value: Any) -> str:
    """OpenCLI reports Twitter's legacy stamp; downstream filters only read ISO."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
        return text
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %z %Y").isoformat()
    except ValueError:
        return text


def _parse_twitter_posts(stdout: str, source: str) -> List[Dict[str, Any]]:
    payload = json.loads(stdout)
    if isinstance(payload, dict):
        if payload.get("ok") is False:
            error = payload.get("error", {})
            message = error.get("message", "Twitter returned an error") if isinstance(error, dict) else str(error)
            raise ValueError(message)
        posts = payload.get("data", [])
    elif isinstance(payload, list):
        posts = payload
    else:
        raise ValueError("Twitter response has no post list")
    if not isinstance(posts, list):
        raise ValueError("Twitter response has no post list")
    if source != "opencli":
        return posts

    normalized = []
    for post in posts:
        if not isinstance(post, dict):
            continue
        author = post.get("author", "")
        if isinstance(author, dict):
            screen_name = author.get("screenName") or author.get("username") or author.get("screen_name") or ""
        else:
            screen_name = author
        normalized.append(
            {
                "id": post.get("id", ""),
                "text": post.get("text", ""),
                "author": {"screenName": str(screen_name)},
                "createdAtISO": _twitter_timestamp_to_iso(post.get("created_at", "")),
            }
        )
    return normalized


def _search_twitter(query: str, since: str, timeout: int) -> List[Dict[str, Any]]:
    # twitter-cli search is currently broken upstream (issue #69); use the
    # browser-backed OpenCLI path directly until that issue is resolved.
    opencli_query = "%s since:%s" % (query, since) if query else "since:%s" % since
    opencli_command = [
        "opencli",
        "twitter",
        "search",
        opencli_query,
        "--product",
        "live",
        "--limit",
        "10",
        "-f",
        "json",
    ]
    try:
        fallback = _run_twitter_opencli(opencli_command, timeout, _external_command_env())
        if fallback.returncode == 0:
            return _parse_twitter_posts(fallback.stdout, source="opencli")
        opencli_failure = fallback.stderr.strip() or "exited with status %s" % fallback.returncode
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        opencli_failure = str(exc)
    raise RuntimeError("Twitter OpenCLI: %s" % opencli_failure)


def _reddit_search_posts(provider: Dict[str, Any], timeout: int) -> List[Dict[str, Any]]:
    command = [
        "opencli",
        "reddit",
        "search",
        provider["reddit_query"],
        "--sort",
        "new",
        "--time",
        "month",
        "--limit",
        "30",
        "-f",
        "json",
    ]
    deadline = time.monotonic() + timeout
    try:
        cli_timeout = min(10.0, max(0.1, deadline - time.monotonic()))
        completed = _run_reddit_opencli(command, cli_timeout, _external_command_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Reddit check failed: %s" % exc) from exc
    except RuntimeError as exc:
        failure_reason = str(exc)
        posts = None
    else:
        failure_reason = ""
        if completed.returncode != 0:
            failure_reason = completed.stderr.strip() or "opencli exited with status %s" % completed.returncode
            posts = None
        else:
            try:
                posts = json.loads(completed.stdout)
                if not isinstance(posts, list):
                    raise ValueError("opencli response is not a post list")
            except (ValueError, TypeError):
                failure_reason = "opencli returned an unreadable response"
                posts = None
    if posts is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("%s; public fallbacks skipped because the timeout budget expired" % failure_reason)
        try:
            posts = _reddit_http_search(provider, min(5.0, remaining))
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            json_failure_reason = str(exc)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    "Reddit check failed: %s; public JSON fallback failed: %s; RSS fallback skipped because the timeout budget expired"
                    % (failure_reason, json_failure_reason)
                ) from exc
            try:
                posts = _reddit_rss_search(provider, remaining)
            except (OSError, RuntimeError, ValueError, TypeError) as rss_exc:
                raise RuntimeError(
                    "Reddit check failed: %s; public JSON fallback failed: %s; RSS fallback failed: %s"
                    % (failure_reason, json_failure_reason, rss_exc)
                ) from rss_exc
    return posts


def check_reddit(provider: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    result = _base_result(provider)
    try:
        posts = _reddit_search_posts(provider, timeout)
    except RuntimeError as exc:
        result["status"] = "unreachable"
        result["reason"] = str(exc)
        return result

    cutoff = time.time() - SOCIAL_LOOKBACK_DAYS * 24 * 60 * 60
    leads = []
    for post in posts:
        if not isinstance(post, dict):
            continue
        try:
            created_at = float(post.get("created_utc", 0))
        except (TypeError, ValueError):
            continue
        text = "%s\n%s" % (post.get("title", ""), post.get("selftext", ""))
        normalized = text.lower()
        if created_at < cutoff or not any(keyword in normalized for keyword in provider["reddit_keywords"]):
            continue
        if not any(term in normalized for term in _TWITTER_POSITIVE):
            continue
        if any(term in normalized for term in _TWITTER_NEGATIVE):
            continue
        if any(term in normalized for term in _SOCIAL_AD_TERMS):
            continue
        post_id = str(post.get("id", ""))
        url = str(post.get("url", ""))
        if not post_id or not url:
            continue
        leads.append(
            {
                "id": "reddit:%s" % post_id,
                "author": str(post.get("author", "")),
                "created_at": int(created_at),
                "text": text[:500],
                "url": url,
            }
        )
    result["posts"] = leads[:10]
    result["status"] = "lead" if result["posts"] else "no_recent_signal"
    result["confidence"] = "low"
    result["reason"] = "community Reddit posts mention a current sale or restock; verify before purchase" if result["posts"] else "no recent Reddit sale or restock signal"
    return result


def check_twitter_discovery(provider: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    result = _base_result(provider)
    since = (date.today() - timedelta(days=SOCIAL_LOOKBACK_DAYS)).isoformat()
    try:
        posts = _search_twitter(provider["twitter_query"], since, timeout)
    except RuntimeError as exc:
        result["status"] = "unreachable"
        result["reason"] = "Twitter/X discovery failed: %s" % exc
        return result

    result["posts"] = filter_discovery_posts(posts, source="x")
    result["status"] = "lead" if result["posts"] else "no_recent_signal"
    result["confidence"] = "low"
    result["reason"] = "community X discovery posts contain concrete VPS evidence; verify before purchase" if result["posts"] else "no recent concrete VPS discovery signal on X"
    return result


def check_exa_discovery(provider: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    result = _base_result(provider)
    try:
        posts = _search_exa(provider["exa_query"], timeout)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        result["status"] = "unreachable"
        result["reason"] = "Exa discovery failed: %s" % exc
        return result
    result["posts"] = filter_discovery_posts(posts, source="exa")
    result["status"] = "lead" if result["posts"] else "no_recent_signal"
    result["confidence"] = "low"
    result["reason"] = "Exa web results contain concrete recent VPS evidence; verify before purchase" if result["posts"] else "no recent concrete VPS discovery signal from Exa"
    return result


def check_reddit_discovery(provider: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    result = _base_result(provider)
    try:
        posts = _reddit_search_posts(provider, timeout)
    except RuntimeError as exc:
        result["status"] = "unreachable"
        result["reason"] = str(exc)
        return result
    result["posts"] = filter_discovery_posts(posts, source="reddit")
    result["status"] = "lead" if result["posts"] else "no_recent_signal"
    result["confidence"] = "low"
    result["reason"] = "community Reddit discovery posts contain concrete VPS evidence; verify before purchase" if result["posts"] else "no recent concrete VPS discovery signal on Reddit"
    return result


def _fetch_official(url: str, timeout: int) -> Tuple[int, str]:
    failure: Optional[RuntimeError] = None
    deadline = time.monotonic() + max(0, timeout)
    for attempt in range(2):
        if attempt == 0:
            attempt_timeout: float = timeout
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            attempt_timeout = max(0.1, min(float(timeout), remaining))
        try:
            status_code, text = fetch(url, timeout=attempt_timeout)
        except RuntimeError as exc:
            failure = exc
        else:
            if status_code not in {500, 502, 503, 504} or attempt == 1:
                return status_code, text
            failure = RuntimeError("HTTP %s" % status_code)
        if attempt == 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.25, max(0.0, timeout / 20), remaining))
    raise failure or RuntimeError("official source fetch failed")


def check_provider(
    provider: Dict[str, Any],
    timeout: int = 20,
    social_timeout: Optional[int] = None,
    fetch_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if social_timeout is not None and provider["kind"] in {
        "twitter_search",
        "reddit_search",
        "twitter_discovery",
        "reddit_discovery",
        "exa_discovery",
    }:
        timeout = social_timeout
    if provider["kind"] == "twitter_search":
        return check_twitter(provider, timeout)
    if provider["kind"] == "reddit_search":
        return check_reddit(provider, timeout)
    if provider["kind"] == "twitter_discovery":
        return check_twitter_discovery(provider, timeout)
    if provider["kind"] == "exa_discovery":
        return check_exa_discovery(provider, timeout)
    if provider["kind"] == "reddit_discovery":
        return check_reddit_discovery(provider, timeout)
    fetch_url = provider.get("fetch_url", provider["url"])
    try:
        cached = fetch_cache.get(fetch_url) if fetch_cache is not None else None
        if cached is not None:
            if isinstance(cached, RuntimeError):
                raise cached
            status_code, text = cached
        else:
            try:
                status_code, text = _fetch_official(fetch_url, timeout)
            except RuntimeError as exc:
                if fetch_cache is not None:
                    fetch_cache[fetch_url] = exc
                raise
            if fetch_cache is not None:
                fetch_cache[fetch_url] = (status_code, text)
    except RuntimeError as exc:
        result = _base_result(provider)
        result["status"] = "unreachable"
        result["reason"] = str(exc)
        return result
    if provider["kind"] == "frantech_html":
        result = check_frantech_html(provider, status_code, text)
    elif provider["kind"] == "counted_html":
        result = check_counted_html(provider, status_code, text)
    elif provider["kind"] == "bwh_json":
        result = check_bwh_json(provider, status_code, text)
    elif provider["kind"] == "bytevirt_json":
        result = check_bytevirt_json(provider, status_code, text)
    elif provider["kind"] == "whmcs_offer_html":
        result = check_whmcs_offer_html(provider, status_code, text)
    elif provider["kind"] == "dedione_html":
        result = check_dedione_html(provider, status_code, text)
    elif provider["kind"] == "novixlink_markdown":
        result = check_novixlink_markdown(provider, status_code, text)
    elif provider["kind"] == "zorocloud_html":
        result = check_zorocloud_html(provider, status_code, text)
    elif provider["kind"] == "colocrossing_markdown":
        result = check_colocrossing_markdown(provider, status_code, text)
    elif provider["kind"] == "yt_net_markdown":
        result = check_yt_net_markdown(provider, status_code, text)
    else:
        result = check_html(provider, status_code, text)
    result["http_status"] = status_code
    return result


def run_checks(
    providers: Iterable[Dict[str, Any]],
    timeout: int,
    social_timeout: int,
    run_timeout: int = 300,
) -> List[Dict[str, Any]]:
    results = []
    fetch_cache: Dict[str, Any] = {}
    twitter_failure_count = 0
    twitter_circuit_reason = ""
    twitter_kinds = {"twitter_search", "twitter_discovery"}
    social_kinds = twitter_kinds | {
        "reddit_search",
        "reddit_discovery",
        "exa_discovery",
    }
    deadline = time.monotonic() + run_timeout if run_timeout > 0 else None
    for provider in providers:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result = _base_result(provider)
                result["status"] = "skipped_dependency"
                result["reason"] = "run deadline exhausted before this source"
                results.append(result)
                continue
            provider_timeout = max(
                1,
                min(
                    social_timeout if provider["kind"] in social_kinds else timeout,
                    int(remaining),
                ),
            )
        else:
            provider_timeout = (
                social_timeout if provider["kind"] in social_kinds else timeout
            )
        if provider["kind"] in twitter_kinds and twitter_circuit_reason:
            result = _base_result(provider)
            result["status"] = "skipped_dependency"
            result["reason"] = "Twitter/X backend circuit open: %s" % twitter_circuit_reason
            results.append(result)
            continue
        try:
            result = check_provider(
                provider,
                provider_timeout,
                provider_timeout,
                fetch_cache=fetch_cache,
            )
        except Exception as exc:
            result = _base_result(provider)
            result["status"] = "unreachable"
            result["reason"] = "internal check error (%s): %s" % (
                type(exc).__name__,
                exc,
            )
        if provider["kind"] in twitter_kinds:
            if result.get("status") == "unreachable":
                twitter_failure_count += 1
                reason = str(result.get("reason", ""))
                normalized = reason.lower()
                if (
                    "http 429" in normalized
                    or "rate-limit" in normalized
                    or twitter_failure_count >= 2
                ):
                    twitter_circuit_reason = reason
            else:
                twitter_failure_count = 0
        results.append(result)
    return results


def select_providers(cn2_only: bool = False, all_providers: bool = False) -> Iterable[Dict[str, Any]]:
    for provider in PROVIDERS:
        if not all_providers and not provider.get("focus", False):
            continue
        if cn2_only and provider["priority"] != "cn2":
            continue
        yield provider


def select_social_providers(cn2_only: bool = False, all_providers: bool = False) -> Iterable[Dict[str, Any]]:
    for provider in SOCIAL_PROVIDERS:
        if not all_providers and not provider.get("focus", False):
            continue
        if cn2_only and provider["priority"] != "cn2":
            continue
        yield provider


def select_non_social_providers(cn2_only: bool = False, all_providers: bool = False) -> Iterable[Dict[str, Any]]:
    for provider in select_providers(cn2_only=cn2_only, all_providers=all_providers):
        if provider["kind"] in ("twitter_search", "reddit_search"):
            continue
        yield provider


def select_sources(cn2_only: bool = False, all_providers: bool = False) -> Iterable[Dict[str, Any]]:
    social_kinds = {"twitter_search", "reddit_search"}
    official = (
        provider
        for provider in select_providers(cn2_only=cn2_only, all_providers=all_providers)
        if provider["kind"] not in social_kinds
    )
    embedded_social = (
        provider
        for provider in select_providers(cn2_only=cn2_only, all_providers=all_providers)
        if provider["kind"] in social_kinds
    )
    exa = (
        provider
        for provider in EXA_DISCOVERY_PROVIDERS
        if (all_providers or provider.get("focus", False))
        and (not cn2_only or provider["priority"] == "cn2")
    )
    return chain(
        official,
        exa,
        embedded_social,
        select_social_providers(cn2_only=cn2_only, all_providers=all_providers),
        (
            provider
            for provider in DISCOVERY_PROVIDERS
            if (all_providers or provider.get("focus", False))
            and (not cn2_only or provider["priority"] == "cn2")
        ),
    )


def monitorability(
    cn2_only: bool = False,
    all_providers: bool = False,
    bytevirt_only: bool = False,
    legacy: bool = False,
) -> List[Dict[str, str]]:
    if not legacy:
        targets = [
            {
                "id": f"greencloud-tokyo-iij-{key.lower()}",
                "provider": "GreenCloud",
                "region": "Tokyo, JP",
                "priority": "value",
                "level": "stock",
                "source": greencloud_source.STORE_URL,
                "reason": f"product ID {product_id} ({key}), up to USD ${greencloud_source.PRICE_CEILING_USD_YEAR:.0f}/year, Tokyo IIJ",
            }
            for product_id, key in greencloud_source.PRODUCTS.items()
        ]
        targets.append({
            "id": "greencloud-tokyo-premium-mini", "provider": "GreenCloud",
            "region": "Tokyo, JP", "priority": "value", "level": "stock",
            "source": greencloud_source.MINI_STORE,
            "reason": f"Tokyo CN Premium Mini, up to USD ${greencloud_source.MINI_LIMIT}/month",
        })
        targets.extend([
            {
                "id": "bytevirt-jp-isp-series",
                "provider": "ByteVirt",
                "region": "Japan",
                "priority": "value",
                "level": "stock",
                "source": bytevirt_source.CATALOG_URL,
                "reason": "official public catalog checks Japan ISP products with a dedicated IPv4 and eligible monthly USD price",
            },
            {
                "id": "bytevirt-la-cn2-gia-series",
                "provider": "ByteVirt",
                "region": "Los Angeles, US",
                "priority": "cn2",
                "level": "stock",
                "source": bytevirt_source.CATALOG_URL,
                "reason": "official public catalog checks Los Angeles CN2 GIA products with a dedicated IPv4 and eligible monthly USD price",
            },
            {
                "id": "bytevirt-jp-324-prepaid",
                "provider": "ByteVirt",
                "region": "Japan",
                "priority": "value",
                "level": "stock",
                "source": bytevirt_source.CATALOG_URL,
                "reason": "PID 324, up to $25/quarter, $40/half-year or $69/year; one stock signal",
            },
            {
                "id": "bytevirt-la-329-annual",
                "provider": "ByteVirt",
                "region": "Los Angeles, US",
                "priority": "cn2",
                "level": "stock",
                "source": bytevirt_source.CATALOG_URL,
                "reason": "official public catalog checks PID 329 annual USD pricing up to $66 and stock",
            },
            {
                "id": yinnet_source.SOURCE_KEY,
                "provider": "YINNET",
                "region": "Singapore",
                "priority": "value",
                "level": "stock",
                "source": yinnet_source.LISTING_URL,
                "reason": "official public listing checks VPS ① monthly price and orderability signals",
            },
        ])
        targets.extend(
            {
                "id": f"bytevirt-{key}-quarter",
                "provider": "ByteVirt",
                "region": "Tokyo, Japan",
                "priority": "value",
                "level": "stock",
                "source": bytevirt_source.CATALOG_URL,
                "reason": f"PID {key} ({name}), up to USD {ceiling}/quarter",
            }
            for key, (name, ceiling) in bytevirt_source.JP_PREMIUM_QUARTERLY.items()
        )
        if bytevirt_only:
            return [row for row in targets if row["provider"] == "ByteVirt"]
        targets.extend(
            {
                "id": f"wepc-{slug}",
                "provider": "WePC",
                "region": region,
                "priority": "value",
                "level": "stock",
                "source": wepc_source.STORE_URL,
                "reason": f"{name}, up to AUD {wepc_source.PRICE_CEILING_AUD}/month",
            }
            for name, region, slug in wepc_source.PLANS.values()
        )
        targets.extend(
            {
                "id": f"zgocloud-tokyo-{key}",
                "provider": "ZgoCloud",
                "region": zgocloud_source.REGION,
                "priority": "value",
                "level": "stock",
                "source": zgocloud_source.STORE_URL,
                "reason": f"PID {key} ({name}), up to USD {ceiling}/quarter",
            }
            for key, (name, ceiling) in zgocloud_source.PLANS.items()
        )
        return targets

    rows = []
    providers = (
        (provider for provider in PROVIDERS if provider["kind"] == "bytevirt_json")
        if bytevirt_only
        else select_non_social_providers(cn2_only=cn2_only, all_providers=all_providers)
    )
    for provider in providers:
        kind = provider["kind"]
        if kind == "frantech_html":
            level = "stock"
            reason = "public FranTech cart page exposes per-plan inventory counts"
        elif kind == "counted_html":
            level = "stock"
            reason = "public page exposes per-plan inventory counts when reachable"
        elif kind == "bwh_json":
            level = "stock"
            reason = "public order JSON exposes matching datacenters and product outOfStock state"
        elif kind == "bytevirt_json":
            level = "stock"
            reason = "official public catalog JSON exposes exact SKU, monthly USD price, dedicated IPv4, and stock quantity"
        elif kind == "whmcs_offer_html":
            level = "stock"
            reason = "official WHMCS offer page exposes per-plan enabled or out-of-stock order state"
        elif kind == "novixlink_markdown":
            level = "stock"
            reason = "official NovixLink page exposes per-plan price and order or sold-out state"
        elif kind == "zorocloud_html":
            level = "stock"
            reason = "official ZoroCloud page exposes target plan price, inventory count, and order state"
        elif kind == "colocrossing_markdown":
            level = "order_signal"
            reason = "official configuration page exposes the target monthly price and configure action, but not inventory counts or per-location stock"
        elif kind == "yt_net_markdown":
            level = "order_signal"
            reason = "official YT.NET deployment page exposes the target CNY price and sold-out label, but not a numeric inventory count"
        elif kind == "dedione_html":
            level = "order_signal"
            reason = "official DediOne product card exposes the target price and order action, but not a numeric inventory count"
        elif provider.get("stock_signal") == "catalog":
            level = "catalog_only"
            reason = "public catalog is reachable, but checkout inventory is not exposed"
        elif kind == "html":
            level = "order_signal"
            reason = "public page exposes order/provision text, but checkout inventory may still change"
        else:
            level = "unknown"
            reason = "no non-social stock signal is configured"
        rows.append(
            {
                "id": provider["id"],
                "provider": provider["provider"],
                "region": provider["region"],
                "priority": provider["priority"],
                "level": level,
                "source": provider["url"],
                "reason": reason,
            }
        )
    return rows


def _state_path(value: Optional[str], legacy: bool = False) -> Path:
    if value:
        return Path(value).expanduser()
    filename = "vps-stock.json" if legacy else "vps-stock-targets.json"
    return Path.home() / ".cache" / "vps-stock-opencli" / filename


def _previous_state_path(state_file: Path) -> Path:
    return state_file.with_name(state_file.name + ".prev")


def _last_run_path(state_file: Path) -> Path:
    return state_file.with_name(state_file.name + ".last-run.json")


def _pending_notification_path(state_file: Path) -> Path:
    return state_file.with_name(state_file.name + ".pending-notification.json")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=".%s." % path.name,
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.chmod(0o600)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _read_state(state_file: Path) -> Tuple[Dict[str, Any], bool]:
    if not state_file.exists():
        return {}, False
    try:
        payload = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("cannot read state file: %s" % exc) from exc
    if not isinstance(payload, dict):
        raise RuntimeError("state file root must be a JSON object")
    invalid_ids = [
        source_id
        for source_id, item in payload.items()
        if not isinstance(source_id, str) or not isinstance(item, dict)
    ]
    if invalid_ids:
        raise RuntimeError("state file contains invalid source records")
    return payload, True


def _social_post_created_at(post: Dict[str, Any]) -> Optional[float]:
    value = post.get("created_at", post.get("created_utc"))
    if isinstance(value, (int, float)):
        return float(value)
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _discovery_state_post_is_valid(post: Dict[str, Any], source_id: str, now: float) -> bool:
    if not source_id.startswith("vps-discovery-"):
        return True
    post_id = str(post.get("id", ""))
    source = "x" if post_id.startswith("x:") else "exa" if post_id.startswith("exa:") else "reddit"
    raw_post = dict(post)
    raw_post["id"] = post_id.split(":", 1)[-1]
    if source == "x":
        raw_post["createdAtISO"] = post.get("created_at", "")
        raw_post["text"] = post.get("text", post.get("title", ""))
    elif source == "exa":
        raw_post["createdAtISO"] = post.get("created_at", "")
        raw_post["title"] = post.get("title", "")
        raw_post["text"] = post.get("text", "")
    else:
        raw_post["created_utc"] = post.get("created_at", 0)
        raw_post["title"] = post.get("title", "")
        raw_post["selftext"] = post.get("text", "")
    return bool(filter_discovery_posts([raw_post], now=now, source=source))


def prune_state_posts(state: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    cutoff = now - SOCIAL_LOOKBACK_DAYS * 24 * 60 * 60
    cleaned = {}
    for source_id, item in state.items():
        if not isinstance(item, dict):
            continue
        copied = dict(item)
        posts = item.get("posts")
        if isinstance(posts, list):
            copied["posts"] = []
            for post in posts:
                if not isinstance(post, dict):
                    continue
                created_at = _social_post_created_at(post)
                if created_at is None or created_at < cutoff:
                    continue
                if _discovery_state_post_is_valid(post, source_id, now):
                    copied["posts"].append(post)
        cleaned[source_id] = copied
    return cleaned


_NON_PERSISTENT_STATUSES = {
    "blocked",
    "unreachable",
    "unknown",
    "skipped_dependency",
}
_EXCEPTION_STATUSES = _NON_PERSISTENT_STATUSES | {"offer_changed"}
_UNOBSERVED_STATUS = "unobserved"


def _post_ids(posts: Any) -> List[str]:
    if not isinstance(posts, list):
        return []
    return [
        str(post["id"])
        for post in posts
        if isinstance(post, dict) and post.get("id")
    ]


def _known_post_ids(item: Dict[str, Any]) -> List[str]:
    known = []
    stored_seen = item.get("seen_post_ids", [])
    if not isinstance(stored_seen, list):
        stored_seen = []
    for post_id in stored_seen + _post_ids(item.get("posts")):
        value = str(post_id)
        if value and value not in known:
            known.append(value)
    return known


def merge_state(
    old: Dict[str, Any], results: Iterable[Dict[str, Any]]
) -> Dict[str, Any]:
    merged = dict(old)
    for result in results:
        source_id = str(result.get("id", ""))
        if not source_id:
            continue
        if result.get("status") in _NON_PERSISTENT_STATUSES:
            previous = dict(old.get(source_id, {}))
            if not previous:
                previous = {
                    key: result[key]
                    for key in (
                        "id",
                        "provider",
                        "region",
                        "priority",
                        "network",
                        "source",
                        "checked_via",
                    )
                    if key in result
                }
            if previous.get("status") in _NON_PERSISTENT_STATUSES or not previous.get("status"):
                previous["status"] = _UNOBSERVED_STATUS
            previous["last_attempt"] = {
                "status": result.get("status"),
                "checked_at": result.get("checked_at", int(time.time())),
                "reason": result.get("reason", ""),
            }
            merged[source_id] = previous
            continue
        copied = dict(result)
        previous = old.get(source_id, {})
        if (
            "posts" in copied
            or previous.get("posts") is not None
            or previous.get("seen_post_ids") is not None
        ):
            seen = _known_post_ids(previous)
            for post_id in _post_ids(copied.get("posts")):
                if post_id not in seen:
                    seen.append(post_id)
            copied["seen_post_ids"] = seen[-200:]
        merged[source_id] = copied
    return merged


def dedupe_discovery_results(results: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    cleaned = []
    for result in results:
        copied = dict(result)
        if str(result.get("id", "")).startswith("vps-discovery-"):
            posts = []
            for post in result.get("posts", []):
                post_id = post.get("id") if isinstance(post, dict) else None
                if post_id and post_id in seen:
                    continue
                if post_id:
                    seen.add(post_id)
                posts.append(post)
            copied["posts"] = posts
            if result.get("status") == "lead" and not posts:
                copied["status"] = "no_recent_signal"
                copied["reason"] = "duplicate discovery posts were removed"
        cleaned.append(copied)
    return cleaned


def _notification_record(transitions: List[Dict[str, Any]]) -> Dict[str, Any]:
    canonical = json.dumps(
        transitions,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "event_id": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "items": transitions,
    }


def _notify(
    url: str,
    transitions: List[Dict[str, Any]],
    timeout: int,
    event_id: str = "",
) -> None:
    payload = json.dumps(
        {
            "event": "vps_stock_transition",
            "event_id": event_id,
            "items": transitions,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if event_id:
        headers["Idempotency-Key"] = event_id
    request = Request(url, data=payload, headers=headers, method="POST")
    with urlopen(request, timeout=timeout) as response:
        if int(response.status) >= 300:
            raise RuntimeError("notification HTTP %s" % response.status)


def find_transitions(results: Iterable[Dict[str, Any]], old: Dict[str, Any]) -> List[Dict[str, Any]]:
    transitions = []
    for result in results:
        previous = old.get(result["id"], {})
        previous_status = previous.get("status")
        source_has_baseline = bool(previous) and previous_status not in (
            _NON_PERSISTENT_STATUSES | {_UNOBSERVED_STATUS}
        )
        stock_transition = (
            source_has_baseline
            and result["status"] == "available"
            and previous_status != "available"
        )
        current_posts = set(_post_ids(result.get("posts")))
        previous_posts = set(_known_post_ids(previous))
        social_transition = source_has_baseline and bool(current_posts - previous_posts)
        if stock_transition:
            event = dict(result)
            transitions.append(event)
        elif social_transition:
            event = dict(result)
            event["event"] = "social_lead"
            event["new_post_ids"] = sorted(current_posts - previous_posts)
            transitions.append(event)
    return transitions


def reconcile_bytevirt_catalog(old: Dict[str, Any], results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A new SKU in an established catalog was absent at the previous check."""
    rows = [r for r in results if r.get("provider") == "ByteVirt"]
    observed = {"available", "out_of_stock", "ineligible"}
    if not any(r["status"] in observed for r in rows):
        return old
    previous_ids = {key for key in old if re.fullmatch(r"bytevirt-\d+(?:-year|-prepaid)?", key)}
    if not any(old[key].get("status") in observed for key in previous_ids):
        return old
    current_ids = {r["id"] for r in rows}
    baseline = old.copy()
    for key in previous_ids - current_ids:
        del baseline[key]
    for row in rows:
        if (row["status"] in observed and row["id"] not in baseline
                and not row["id"].endswith("-quarter")):
            baseline[row["id"]] = {"status": "absent"}
    return baseline


def _external_observation(
    source: str,
    key: str,
    record: Dict[str, Any],
    error: str = "",
) -> Dict[str, Any]:
    """Normalize a standalone collector result into the persisted CLI schema."""
    currency = "USD"
    product_id = None
    priority = "value"
    if source == "bytevirt":
        annual = key == "329-year"
        product_key = key.removesuffix("-year")
        region = record.get("region")
        if not isinstance(region, str) or region not in {"Japan", "Los Angeles, US", "US (LA)"}:
            region = "Los Angeles, US" if product_key in {"329", "330", "290", "291", "292", "293", "296"} else "Japan"
        is_la = region != "Japan"
        plan_name = record.get("name") if isinstance(record.get("name"), str) else "ByteVirt PID %s" % key
        source_url = record.get("url") if isinstance(record.get("url"), str) else bytevirt_source.STORE_URL
        item_id = "bytevirt-%s" % key
        product_id = key
        provider_name = "ByteVirt"
        priority = "cn2" if is_la else "value"
        network = "Los Angeles CN2 GIA; route performance unverified" if is_la else "Japan ISP; route performance unverified"
        ceiling = bytevirt_source.LA_ANNUAL_CEILING_USD if annual else bytevirt_source.PRICE_CEILING_USD
        expected_period = "year" if annual else "month"
        if key == bytevirt_source.JP_PREPAID_KEY:
            expected_period = record.get("period", "quarter")
            ceiling = bytevirt_source.JP_TERM_LIMITS.get(expected_period, 0)
        elif key in bytevirt_source.JP_PREMIUM_QUARTERLY:
            plan_name, ceiling = bytevirt_source.JP_PREMIUM_QUARTERLY[key]
            item_id = f"bytevirt-{key}-quarter"
            region = "Tokyo, Japan"
            network = "Tokyo China Optimized; route performance unverified"
            expected_period = "quarter"
    elif source == "wepc":
        plan_name, region, slug = wepc_source.PLANS[key]
        source_url = f"{wepc_source.STORE_URL}/{slug}"
        item_id = f"wepc-{slug}"
        provider_name = "WePC"
        product_id = key.removeprefix("product")
        network = "Australia residential VPS; provider claim"
        ceiling = wepc_source.PRICE_CEILING_AUD
        expected_period = "month"
        currency = "AUD"
    elif source == "zgocloud":
        plan_name, ceiling = zgocloud_source.PLANS[key]
        plan_name = f"Tokyo Intel VPS - {plan_name}"
        source_url = zgocloud_source.STORE_URL
        item_id = f"zgocloud-tokyo-{key}"
        provider_name = "ZgoCloud"
        product_id = key
        region = zgocloud_source.REGION
        network = "Tokyo China Optimised; route performance unverified"
        expected_period = "quarter"
    elif source == "greencloud" and key == greencloud_source.MINI_KEY:
        plan_name = greencloud_source.MINI_NAME
        ceiling = greencloud_source.MINI_LIMIT
        source_url = greencloud_source.MINI_STORE
        item_id = "greencloud-tokyo-premium-mini"
        provider_name = "GreenCloud"
        product_id = key
        region = "Tokyo, JP"
        network = "Tokyo CN Premium; provider lists CMIN2"
        expected_period = "month"
    elif source == "greencloud":
        plan_name = greencloud_source.PRODUCTS[key]
        ceiling = greencloud_source.PRICE_CEILING_USD_YEAR
        source_url = greencloud_source.STORE_URL
        item_id = f"greencloud-tokyo-iij-{plan_name.lower()}"
        provider_name = "GreenCloud"
        product_id = key
        region = "Tokyo, JP"
        network = "Tokyo IIJ; route optimization unconfirmed"
        expected_period = "year"
    else:
        plan_name = record.get("name") if isinstance(record.get("name"), str) else yinnet_source.PRODUCT_NAME
        source_url = record.get("url") if isinstance(record.get("url"), str) else yinnet_source.LISTING_URL
        item_id = key
        provider_name = "YINNET"
        region = yinnet_source.REGION
        network = "Singapore VPS; route performance unverified"
        ceiling = bytevirt_source.PRICE_CEILING_USD
        expected_period = "month"

    provider = {
        "id": item_id,
        "provider": provider_name,
        "region": region,
        "priority": priority,
        "network": network,
        "url": source_url,
        "fetch_url": source_url,
    }
    result = _base_result(provider)
    available = record.get("available")
    quantity = record.get("quantity")
    price_value = record.get("price")
    if quantity is not None and (
        isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0
    ):
        available = None
    valid_price = price_value is None
    if price_value is not None:
        try:
            valid_price = (
                not isinstance(price_value, bool)
                and isinstance(price_value, (int, float))
                and math.isfinite(float(price_value))
                and price_value > 0
            )
        except (OverflowError, TypeError, ValueError):
            valid_price = False
    if not valid_price:
        available = None
    period = record.get("period", expected_period)
    if period != expected_period or record.get("currency", currency) != currency:
        available = None

    eligible_price = valid_price and price_value is not None and price_value <= ceiling
    if available is True and quantity == 0:
        available = None
    if available is True and price_value is None:
        available = None
    elif available is False and quantity is not None and quantity > 0 and eligible_price:
        available = None

    if error:
        available = None
    if available is None:
        result["status"] = "unknown"
        result["reason"] = error or "source result is incomplete or internally inconsistent"
    elif available is False and not eligible_price and (
        source == "bytevirt" or price_value is not None
    ):
        result["status"] = "ineligible"
        result["reason"] = f"offer is outside the configured {currency} price or billing-period target"
    elif available is False:
        result["status"] = "out_of_stock"
        result["reason"] = "official source reports the monitored offer unavailable"
    elif not eligible_price:
        result["status"] = "ineligible"
        result["reason"] = f"offer is above the configured {currency} price ceiling"
    else:
        result["status"] = "available"
        result["reason"] = "official source reports an eligible offer in stock"

    result["confidence"] = "high" if available is not None else "none"
    result["plans"] = [
        {
            "plan": plan_name,
            "product_id": product_id,
            "available": result["status"] == "available",
            "count": quantity,
            "price": (
                {
                    "amount": price_value,
                    "currency": currency,
                    "period": period,
                    "price_eligible": bool(eligible_price),
                }
                if price_value is not None
                else None
            ),
        }
    ]
    if result["status"] == "unknown":
        result["plans"] = []
    return result


def run_target_checks(bytevirt_only: bool = False, timeout: float = 20, run_timeout: float = 300) -> List[Dict[str, Any]]:
    """Run each selected target collector once within the shared request budget."""
    results: List[Dict[str, Any]] = []
    deadline = time.monotonic() + run_timeout if run_timeout > 0 else None

    def request_timeout() -> float:
        remaining = timeout if deadline is None else min(timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("source-check budget exhausted")
        return remaining

    try:
        bytevirt_rows = bytevirt_source.collect(timeout=request_timeout())
        if not isinstance(bytevirt_rows, dict):
            raise ValueError("ByteVirt collector returned an invalid result")
        for key, row in bytevirt_rows.items():
            if not isinstance(key, str) or not isinstance(row, dict):
                continue
            results.append(_external_observation("bytevirt", key, row))
    except Exception as exc:
        reason = "ByteVirt source failed (%s)" % type(exc).__name__
        for key, name, region in (
            ("325", "VPS-1024-KVM-ISP-JP", "Japan"),
            ("330", "VPS-1024-KVM-CN2 GIA LA", "Los Angeles, US"),
            ("329-year", "VPS-512-KVM-CN2 GIA LA annual", "Los Angeles, US"),
            (bytevirt_source.JP_PREPAID_KEY, "VPS-512-KVM-ISP-JP", "Japan"),
            *((key, name, "Tokyo, Japan") for key, (name, _) in bytevirt_source.JP_PREMIUM_QUARTERLY.items()),
        ):
            results.append(
                _external_observation(
                    "bytevirt",
                    key,
                    {"name": name, "region": region, "available": None},
                    error=reason,
                )
            )

    if bytevirt_only:
        return results

    try:
        greencloud_rows = greencloud_source.collect(timeout=request_timeout())
        if not isinstance(greencloud_rows, dict):
            raise ValueError("GreenCloud collector returned an invalid result")
    except Exception as exc:
        reason = "GreenCloud source failed (%s)" % type(exc).__name__
        results.extend(
            _external_observation("greencloud", key, {}, error=reason)
            for key in (*greencloud_source.PRODUCTS, greencloud_source.MINI_KEY)
        )
    else:
        for key, row in greencloud_rows.items():
            if isinstance(row, dict):
                results.append(_external_observation("greencloud", key, row))

    for source, collector, keys in (
        ("yinnet", yinnet_source, (yinnet_source.SOURCE_KEY,)),
        ("wepc", wepc_source, wepc_source.PLANS),
        ("zgocloud", zgocloud_source, zgocloud_source.PLANS),
    ):
        try:
            rows = collector.collect(timeout=request_timeout())
            if not isinstance(rows, dict):
                raise ValueError("collector returned an invalid result")
        except Exception as exc:
            reason = f"{source} source failed ({type(exc).__name__})"
            results.extend(_external_observation(source, key, {}, error=reason) for key in keys)
            continue
        for key in keys:
            row = rows.get(key)
            if isinstance(row, dict):
                results.append(_external_observation(source, key, row))
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="use the historic broad source list and its independent state file",
    )
    parser.add_argument("--cn2-only", action="store_true", help="only monitor CN2-optimized US offers")
    parser.add_argument(
        "--bytevirt-only",
        action="store_true",
        help="only monitor the configured ByteVirt offers",
    )
    parser.add_argument("--all", action="store_true", help="include non-focus sources")
    parser.add_argument("--no-social", action="store_true", help="skip X/Reddit lead checks")
    parser.add_argument("--monitorability", action="store_true", help="print non-social monitorability matrix and exit")
    parser.add_argument("--state-file", help="state file for transition deduplication")
    parser.add_argument("--notify-url", help="optional webhook URL; sent only on availability transitions")
    parser.add_argument("--full", action="store_true", help="include all checked items in stdout")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--social-timeout", type=int, default=30)
    parser.add_argument(
        "--run-timeout",
        type=int,
        default=300,
        help="overall source-check budget in seconds; 0 disables the deadline",
    )
    args = parser.parse_args(argv)
    legacy_mode = args.legacy or args.cn2_only or args.all or args.no_social

    if args.monitorability:
        print(
            json.dumps(
                {
                    "items": monitorability(
                        args.cn2_only,
                        args.all,
                        args.bytevirt_only,
                        legacy=legacy_mode,
                    )
                },
                ensure_ascii=False,
                indent=2,
            ),
            flush=True,
        )
        return 0

    state_file = _state_path(args.state_file, legacy=legacy_mode)
    try:
        loaded_state, state_exists = _read_state(state_file)
    except RuntimeError as exc:
        print("state read failed: %s" % exc, file=sys.stderr)
        return 2
    pending_path = _pending_notification_path(state_file)
    if args.notify_url and pending_path.exists():
        try:
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
            if not isinstance(pending, dict) or not isinstance(pending.get("items"), list):
                raise ValueError("invalid pending notification")
            _notify(
                args.notify_url,
                pending["items"],
                args.timeout,
                str(pending.get("event_id", "")),
            )
            pending_path.unlink()
        except (OSError, RuntimeError, ValueError) as exc:
            print("pending notification failed: %s" % exc, file=sys.stderr)
            return 2

    check_started_at = time.monotonic()
    if legacy_mode:
        if args.bytevirt_only:
            source_iter = (provider for provider in PROVIDERS if provider["kind"] == "bytevirt_json")
        else:
            source_iter = (
                select_non_social_providers(args.cn2_only, args.all)
                if args.no_social
                else select_sources(args.cn2_only, args.all)
            )
        results = dedupe_discovery_results(
            run_checks(
                source_iter,
                args.timeout,
                args.social_timeout,
                args.run_timeout,
            )
        )
    else:
        results = run_target_checks(args.bytevirt_only, args.timeout, args.run_timeout)
    old = prune_state_posts(loaded_state)
    baseline_created = not state_exists or not old
    if not legacy_mode and not baseline_created:
        old = reconcile_bytevirt_catalog(old, results)
    transitions = [] if baseline_created else find_transitions(results, old)
    exceptions = [
        {
            "id": result["id"],
            "provider": result["provider"],
            "status": result["status"],
            "reason": result.get("reason", ""),
        }
        for result in results
        if result.get("status") in _EXCEPTION_STATUSES
    ]
    output = {
        "checked_at": int(time.time()),
        "duration_seconds": round(time.monotonic() - check_started_at, 3),
        "run_status": "degraded" if exceptions else "complete",
        "baseline_created": baseline_created,
        "transitions": transitions,
        "exceptions": exceptions,
    }
    if args.full:
        output["items"] = results

    pending_record = (
        _notification_record(transitions)
        if args.notify_url and transitions
        else None
    )
    saved_state = merge_state(old, results)
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        if pending_record is not None:
            _atomic_write_text(
                pending_path,
                json.dumps(pending_record, ensure_ascii=False, indent=2) + "\n",
            )
        if state_exists:
            _atomic_write_text(
                _previous_state_path(state_file),
                json.dumps(loaded_state, ensure_ascii=False, indent=2) + "\n",
            )
        _atomic_write_text(
            _last_run_path(state_file),
            json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        )
        _atomic_write_text(
            state_file,
            json.dumps(saved_state, ensure_ascii=False, indent=2) + "\n",
        )
    except OSError as exc:
        if pending_record is not None:
            pending_path.unlink(missing_ok=True)
        print("state artifact write failed: %s" % exc, file=sys.stderr)
        return 2

    if args.notify_url and pending_record is not None:
        try:
            _notify(
                args.notify_url,
                transitions,
                args.timeout,
                pending_record["event_id"],
            )
            pending_path.unlink()
        except (OSError, RuntimeError) as exc:
            print("notification failed: %s" % exc, file=sys.stderr)
            return 2
    print(json.dumps(output, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
