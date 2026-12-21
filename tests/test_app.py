from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from aliexpress_api.backends.base import Backend, SearchPage, SearchQuery
from aliexpress_api.cache import Cache
from aliexpress_api.config import Settings
from aliexpress_api.errors import Blocked, NotFound
from aliexpress_api.main import create_app
from aliexpress_api.mcp_server import build_mcp
from aliexpress_api.models import Market, Product, ProductSummary
from aliexpress_api.service import Service


class FakeBackend(Backend):
    def __init__(self, name, *, enabled=True, error=None, description="Seller text", items=None):
        self.name = name
        self._enabled = enabled
        self.error = error
        self.description_text = description
        self.items = items
        self.calls: list[tuple] = []

    @property
    def enabled(self):
        return self._enabled

    async def search(self, query: SearchQuery, market: Market) -> SearchPage:
        self.calls.append(("search", query.query))
        if self.error:
            raise self.error
        items = (
            self.items
            if self.items is not None
            else [
                ProductSummary(
                    id="1", url="https://www.aliexpress.com/item/1.html", title=f"{self.name} item", price=2.5
                )
            ]
        )
        return SearchPage(items=items, total_results=len(items))

    async def product(self, pid: str, market: Market, *, description: bool = False) -> Product:
        self.calls.append(("product", pid, description))
        if self.error:
            raise self.error
        return Product(
            id=pid,
            url=f"https://www.aliexpress.com/item/{pid}.html",
            title=f'Cable "100W" </script> from {self.name}',
            price=12.5,
            currency=market.currency,
            image="https://ae-pic-a1.aliexpress-media.com/kf/a.jpg",
            description=self.description_text if description and self.name == "browser" else None,
        )


def make(backends: dict, **settings) -> tuple[TestClient, Service]:
    values = {"CACHE_PATH": ":memory:", "AE_CURRENCY": "AUD", "AE_COUNTRY": "AU"}
    values.update(settings)
    config = Settings(**values)
    service = Service(config, Cache(":memory:"), backends=backends)
    return TestClient(create_app(config, service)), service


def test_health():
    client, _ = make({"affiliate": FakeBackend("affiliate", enabled=False), "scrape": FakeBackend("scrape")})
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["backends"]["affiliate"]["enabled"] is False
    assert body["backends"]["scrape"]["enabled"] is True


def test_search_falls_back_and_caches():
    affiliate = FakeBackend("affiliate", enabled=False)
    scrape = FakeBackend("scrape")
    client, _ = make({"affiliate": affiliate, "scrape": scrape})
    first = client.get("/search", params={"q": "usb cable"}).json()
    assert first["meta"]["source"] == "scrape"
    assert first["meta"]["market"] == {"currency": "AUD", "country": "AU", "language": "EN"}
    assert first["meta"]["cached"] is False
    assert first["items"][0]["title"] == "scrape item"
    second = client.get("/search", params={"q": "usb cable"}).json()
    assert second["meta"]["cached"] is True
    assert len(scrape.calls) == 1


def test_search_empty_affiliate_tries_next():
    affiliate = FakeBackend("affiliate", items=[])
    scrape = FakeBackend("scrape")
    client, _ = make({"affiliate": affiliate, "scrape": scrape})
    body = client.get("/search", params={"q": "usb cable"}).json()
    assert body["meta"]["source"] == "scrape"
    assert any("no results" in w for w in body["meta"]["warnings"])


def test_search_all_blocked_is_503():
    client, _ = make(
        {
            "affiliate": FakeBackend("affiliate", enabled=False),
            "scrape": FakeBackend("scrape", error=Blocked("anti-bot page", backend="scrape")),
        }
    )
    response = client.get("/search", params={"q": "usb"})
    assert response.status_code == 503
    assert "scrape: anti-bot page" in response.json()["attempts"]


def test_product_not_found_then_browser():
    affiliate = FakeBackend("affiliate", error=NotFound("not in the affiliate program", backend="affiliate"))
    browser = FakeBackend("browser")
    client, _ = make({"affiliate": affiliate, "browser": browser})
    body = client.get("/product/1005006505041416").json()
    assert body["meta"]["source"] == "browser"
    assert body["product"]["price"] == 12.5


def test_product_not_found_everywhere_is_404():
    affiliate = FakeBackend("affiliate", error=NotFound("unknown", backend="affiliate"))
    browser = FakeBackend("browser", enabled=False)
    client, _ = make({"affiliate": affiliate, "browser": browser})
    assert client.get("/product/1005006505041416").status_code == 404


def test_product_bad_input_is_400():
    client, _ = make({"affiliate": FakeBackend("affiliate")})
    assert client.get("/product", params={"url": "https://example.com/x"}).status_code == 400


def test_description_uses_browser_first():
    affiliate = FakeBackend("affiliate")
    browser = FakeBackend("browser")
    client, _ = make({"affiliate": affiliate, "browser": browser})
    body = client.get(
        "/product",
        params={"url": "https://www.aliexpress.com/item/1005006505041416.html", "include": "description"},
    ).json()
    assert body["meta"]["source"] == "browser"
    assert body["product"]["description"] == "Seller text"
    assert affiliate.calls == []


def test_description_without_browser_warns():
    client, _ = make(
        {"affiliate": FakeBackend("affiliate"), "browser": FakeBackend("browser", enabled=False)}
    )
    body = client.get("/product/1005006505041416", params={"include": "description"}).json()
    assert body["meta"]["source"] == "affiliate"
    assert "description" not in body["product"]
    assert any("BROWSER_CDP_URL" in w for w in body["meta"]["warnings"])


def test_pricebuddy_page_has_json_ld():
    client, _ = make({"affiliate": FakeBackend("affiliate")})
    response = client.get(
        "/pricebuddy", params={"url": "https://www.aliexpress.com/item/1005006505041416.html"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', response.text, re.S)
    data = json.loads(match.group(1))
    assert data["@type"] == "Product"
    assert data["offers"]["price"] == "12.50"
    assert data["offers"]["priceCurrency"] == "AUD"
    assert data["offers"]["availability"] == "https://schema.org/InStock"
    assert "</script> from" not in match.group(1)
    assert '<span id="price">12.50</span>' in response.text


def test_api_key():
    client, _ = make({"affiliate": FakeBackend("affiliate")}, API_KEY="s3cret")
    assert client.get("/health").status_code == 200
    assert client.get("/product/1005006505041416").status_code == 401
    assert (
        client.get("/product/1005006505041416", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    )
    assert client.get("/product/1005006505041416", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert (
        client.get("/pricebuddy", params={"url": "1005006505041416", "api_key": "s3cret"}).status_code == 200
    )
    assert (
        client.get("/pricebuddy", params={"url": "1005006505041416", "api_key": "wrong"}).status_code == 401
    )


def test_mcp_endpoint_requires_key():
    client, _ = make({"affiliate": FakeBackend("affiliate")}, API_KEY="s3cret")
    assert client.post("/mcp/", json={}).status_code == 401


@pytest.mark.asyncio
async def test_mcp_tools():
    config = Settings(CACHE_PATH=":memory:", AE_CURRENCY="AUD", AE_COUNTRY="AU")
    browser = FakeBackend("browser")
    service = Service(
        config, Cache(":memory:"), backends={"affiliate": FakeBackend("affiliate"), "browser": browser}
    )
    async with Client(build_mcp(service)) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert names == {"search_aliexpress", "get_aliexpress_product"}
        result = await client.call_tool("get_aliexpress_product", {"product": "1005006505041416"})
        assert result.data["product"]["description"] == "Seller text"
        assert result.data["meta"]["source"] == "browser"
        found = await client.call_tool("search_aliexpress", {"query": "usb"})
        assert found.data["items"][0]["price"] == 2.5


def test_unexpected_backend_error_falls_back():
    affiliate = FakeBackend("affiliate", error=RuntimeError("driver crashed"))
    browser = FakeBackend("browser")
    client, _ = make({"affiliate": affiliate, "browser": browser})
    body = client.get("/product/1005006505041416").json()
    assert body["meta"]["source"] == "browser"
    assert any("driver crashed" in w for w in body["meta"]["warnings"])
