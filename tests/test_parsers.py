from __future__ import annotations

import pytest

from aliexpress_api.backends.base import to_float, to_int
from aliexpress_api.backends.pdp import (
    check_ret,
    description_text,
    is_token_retry,
    map_pdp,
    parse_mtop_body,
)
from aliexpress_api.backends.scrape import is_block_page, market_cookie, parse_search
from aliexpress_api.errors import AliExpressError, Blocked, InvalidInput, NotFound
from aliexpress_api.ids import product_id


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1005006505041416", "1005006505041416"),
        ("https://www.aliexpress.com/item/1005006505041416.html", "1005006505041416"),
        (
            "https://www.aliexpress.com/item/1005006505041416.html?spm=a2g0o&gatewayAdapt=glo2aus",
            "1005006505041416",
        ),
        ("https://de.aliexpress.com/item/1005006505041416.html", "1005006505041416"),
        ("aliexpress.us/item/1005006505041416.html", "1005006505041416"),
        ("https://m.aliexpress.com/item/1005006505041416.html", "1005006505041416"),
    ],
)
def test_product_id(value, expected):
    assert product_id(value) == expected


@pytest.mark.parametrize(
    "value", ["", "abc", "https://example.com/item/1005006505041416.html", "https://www.aliexpress.com/"]
)
def test_product_id_rejects(value):
    with pytest.raises(InvalidInput):
        product_id(value)


def test_number_helpers():
    assert to_float("AU$1,234.56") == 1234.56
    assert to_float("12,34") == 12.34
    assert to_float(None) is None
    assert to_int("97%") == 97
    assert to_int("60K+ sold") is None


def test_market_cookie(market):
    assert market_cookie(market) == "site=glo&c_tp=AUD&region=AU&b_locale=en_AU"


# ------------------------------------------------------------------ search page


def test_parse_search(fixture_text, market):
    page = parse_search(fixture_text("search.html"), market)
    assert page.total_results == 30486
    assert len(page.items) == 4  # The fixture repeats one item. The parser drops the copy.
    first = page.items[0]
    assert first.id == "1005006505041416"
    assert first.url == "https://www.aliexpress.com/item/1005006505041416.html"
    assert first.price == 1.49
    assert first.currency == "AUD"
    assert first.rating == 4.9
    assert first.orders == 61437
    assert first.orders_text == "60K+ sold"
    assert first.image.startswith("https://")


def test_parse_search_block_page(fixture_text, market):
    html = fixture_text("punish.html")
    assert is_block_page(html)
    with pytest.raises(Blocked):
        parse_search(html, market)


def test_parse_search_without_data(market):
    with pytest.raises(AliExpressError) as info:
        parse_search("<html><body>nothing</body></html>", market)
    assert not isinstance(info.value, Blocked)


# ----------------------------------------------------------------- product data


def test_parse_jsonp():
    assert parse_mtop_body('mtopjsonp2({"ret":["SUCCESS::ok"]})') == {"ret": ["SUCCESS::ok"]}
    assert parse_mtop_body('{"ret":["SUCCESS::ok"]}') == {"ret": ["SUCCESS::ok"]}


def test_token_retry():
    assert is_token_retry({"ret": ["FAIL_SYS_TOKEN_EMPTY::empty"]})
    assert not is_token_retry({"ret": ["SUCCESS::ok"]})


def test_check_ret_blocked():
    with pytest.raises(Blocked):
        check_ret({"ret": ["FAIL_SYS_USER_VALIDATE", "RGV587_ERROR::SM::x"]}, "1")


def test_check_ret_not_found():
    data = {
        "ret": ["SUCCESS::ok"],
        "data": {"result": {"GLOBAL_DATA": {"globalData": {"errorCode": "SITEM_NOT_EXIST"}}}},
    }
    with pytest.raises(NotFound):
        check_ret(data, "1")


def test_map_pdp(pdp_data, market):
    product = map_pdp(check_ret(pdp_data, "1005006505041416"), market)
    assert product.id == "1005006505041416"
    assert product.title.startswith("UGREEN PD100W")
    assert product.price == 1.49
    assert product.original_price == 7.56
    assert product.currency == "AUD"
    assert product.discount_percent == 80
    assert product.rating == 4.9
    assert product.review_count == 6049
    assert product.orders == 50000
    assert product.available is True
    assert product.shop.name == "Ugreen Official Store"
    assert product.shop.positive_feedback_percent == 98.6
    assert len(product.variants) == 40
    variant = product.variants[0]
    assert variant.options == {
        "Ships From": "China Mainland",
        "Color": "100W Metal Grey",
        "Length": "0.5m",
        "Input/Output": "Type-C to Type-C",
    }
    assert variant.price == 3.21
    assert variant.stock == 104
    assert product.stock == sum(v.stock for v in product.variants)
    assert product.specs["Brand Name"] == "UGREEN"
    assert product.shipping.ship_to == "AU"
    assert product.shipping.delivery_days_max == 15
    assert product.description_url.startswith("https://pdp.aliexpress-media.com/")
    assert len(product.images) > 1


def test_description_text(fixture_text):
    text = description_text(fixture_text("desc.htm"))
    lines = text.splitlines()
    assert lines[0] == "About PD100W Model:"
    assert lines[1].startswith("1. 100W Fast Charging")
    assert len(lines) == 6
