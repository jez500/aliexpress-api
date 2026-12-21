from __future__ import annotations

import hashlib
import hmac
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from aliexpress_api.backends.affiliate import AffiliateBackend, sign
from aliexpress_api.backends.base import SearchQuery
from aliexpress_api.config import Settings
from aliexpress_api.errors import AliExpressError, NotConfigured, NotFound

ENDPOINT = "https://api-sg.aliexpress.com/sync"


def settings(**overrides) -> Settings:
    values = {
        "AE_APP_KEY": "key",
        "AE_APP_SECRET": "secret",
        "AE_TRACKING_ID": "track",
        "AE_AFFILIATE_MIN_INTERVAL": 0,
        "CACHE_PATH": ":memory:",
    }
    values.update(overrides)
    return Settings(**values)


PRODUCT = {
    "product_id": 1005006505041416,
    "product_title": "UGREEN cable",
    "target_sale_price": "1.49",
    "target_sale_price_currency": "AUD",
    "target_original_price": "7.56",
    "sale_price": "0.95",
    "sale_price_currency": "USD",
    "discount": "80%",
    "evaluate_rate": "97.5%",
    "lastest_volume": 1234,
    "product_main_image_url": "https://ae-pic-a1.aliexpress-media.com/kf/a.jpg",
    "product_small_image_urls": {"string": ["https://ae-pic-a1.aliexpress-media.com/kf/b.jpg"]},
    "shop_id": 301635,
    "shop_name": "Ugreen Official Store",
    "shop_url": "https://www.aliexpress.com/store/301635",
    "promotion_link": "https://s.click.aliexpress.com/e/_abc",
    "second_level_category_name": "Cables",
}


def detail_response(products):
    return {
        "aliexpress_affiliate_productdetail_get_response": {
            "resp_result": {"resp_code": 200, "result": {"products": {"product": products}}}
        }
    }


def test_sign_matches_hmac_of_sorted_pairs():
    params = {"b": "2", "a": "1", "method": "x"}
    expected = hmac.new(b"secret", b"a1b2methodx", hashlib.sha256).hexdigest().upper()
    assert sign("secret", params) == expected


async def test_not_configured(market):
    backend = AffiliateBackend(
        Settings(CACHE_PATH=":memory:", AE_APP_KEY="", AE_APP_SECRET="", AE_TRACKING_ID="")
    )
    assert not backend.enabled
    with pytest.raises(NotConfigured):
        await backend.product("1", market)


@respx.mock
async def test_product(market):
    route = respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json=detail_response([PRODUCT])))
    backend = AffiliateBackend(settings())
    product = await backend.product("1005006505041416", market)

    sent = parse_qs(route.calls[0].request.content.decode())
    assert sent["method"] == ["aliexpress.affiliate.productdetail.get"]
    assert sent["target_currency"] == ["AUD"]
    assert sent["country"] == ["AU"]
    assert sent["tracking_id"] == ["track"]
    params = {k: v[0] for k, v in sent.items() if k != "sign"}
    assert sent["sign"] == [sign("secret", params)]

    assert product.price == 1.49
    assert product.currency == "AUD"
    assert product.original_price == 7.56
    assert product.discount_percent == 80
    assert product.orders == 1234
    assert product.positive_feedback_percent == 97.5
    assert product.images == [
        "https://ae-pic-a1.aliexpress-media.com/kf/a.jpg",
        "https://ae-pic-a1.aliexpress-media.com/kf/b.jpg",
    ]
    assert product.affiliate_url == "https://s.click.aliexpress.com/e/_abc"
    assert product.shop.name == "Ugreen Official Store"
    assert product.description is None


@respx.mock
async def test_product_not_found(market):
    respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json=detail_response([])))
    with pytest.raises(NotFound):
        await AffiliateBackend(settings()).product("1", market)


@respx.mock
async def test_rate_limit_retry(market, monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr("aliexpress_api.backends.affiliate.asyncio.sleep", fake_sleep)
    limited = {"error_response": {"code": "ApiCallLimit", "msg": "This ban will last 1 more seconds"}}
    respx.post(ENDPOINT).mock(
        side_effect=[httpx.Response(200, json=limited), httpx.Response(200, json=detail_response([PRODUCT]))]
    )
    product = await AffiliateBackend(settings()).product("1005006505041416", market)
    assert product.price == 1.49
    assert waits == [1.5]


@respx.mock
async def test_api_error(market):
    respx.post(ENDPOINT).mock(
        return_value=httpx.Response(200, json={"error_response": {"code": "InvalidApiKey", "msg": "bad key"}})
    )
    with pytest.raises(AliExpressError, match="InvalidApiKey"):
        await AffiliateBackend(settings()).product("1", market)


@respx.mock
async def test_search(market):
    body = {
        "aliexpress_affiliate_product_query_response": {
            "resp_result": {
                "resp_code": 200,
                "result": {"total_record_count": 321, "products": {"product": [PRODUCT]}},
            }
        }
    }
    route = respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json=body))
    page = await AffiliateBackend(settings()).search(
        SearchQuery("usb cable", page=2, page_size=10, sort="price_asc", min_price=1.5, max_price=20), market
    )
    sent = parse_qs(route.calls[0].request.content.decode())
    assert sent["keywords"] == ["usb cable"]
    assert sent["sort"] == ["SALE_PRICE_ASC"]
    assert sent["min_sale_price"] == ["150"]
    assert sent["max_sale_price"] == ["2000"]
    assert sent["page_no"] == ["2"]
    assert sent["ship_to_country"] == ["AU"]
    assert page.total_results == 321
    assert page.items[0].price == 1.49
