"""Parse the product-page data (`mtop.aliexpress.pdp.pc.query`) and the description page."""

from __future__ import annotations

import json
import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..errors import AliExpressError, Blocked, NotFound
from ..ids import absolute_url, product_url
from ..models import Market, Product, Shipping, Shop, Variant
from .base import to_float, to_int

_JSONP = re.compile(r"^\s*[\w.$]+\(([\s\S]*)\)\s*;?\s*$")
_BLOCK_RET = ("RGV587", "FAIL_SYS_USER_VALIDATE", "FAIL_SYS_ILLEGAL_ACCESS")
_TOKEN_RET = ("FAIL_SYS_TOKEN_EMPTY", "FAIL_SYS_TOKEN_EXPIRED", "FAIL_SYS_TOKEN_EXOIRED")


def parse_mtop_body(body: str) -> dict:
    """Parse an MTop response, which may be JSON or JSONP (`mtopjsonp2({...})`)."""
    match = _JSONP.match(body)
    if match:
        body = match.group(1)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise AliExpressError(f"product data was not JSON: {exc}", backend="browser") from exc
    if not isinstance(data, dict):
        raise AliExpressError("product data was not a JSON object", backend="browser")
    return data


def ret_text(data: dict) -> str:
    ret = data.get("ret") or []
    return " ".join(ret) if isinstance(ret, list) else str(ret)


def is_token_retry(data: dict) -> bool:
    """The page's first call often fails with an empty token. The page then retries by itself."""
    return any(code in ret_text(data) for code in _TOKEN_RET)


def check_ret(data: dict, pid: str) -> dict:
    """Return the `result` object, or raise Blocked / NotFound / AliExpressError."""
    ret = ret_text(data)
    if any(code in ret for code in _BLOCK_RET):
        raise Blocked(f"AliExpress refused the product data ({ret.split('::')[0]})", backend="browser")
    if "SUCCESS" not in ret:
        raise AliExpressError(
            f"product data call failed: {ret.split('::')[0] or 'no status'}", backend="browser"
        )
    result = (data.get("data") or {}).get("result")
    if not isinstance(result, dict):
        raise AliExpressError("product data has no result object", backend="browser")
    global_data = (result.get("GLOBAL_DATA") or {}).get("globalData") or {}
    if global_data.get("errorCode") == "SITEM_NOT_EXIST":
        raise NotFound(f"product {pid} does not exist or was removed", backend="browser")
    return result


def _local_price(entry: dict) -> float | None:
    """Read a price from `salePriceLocal` ('AU$13.34|13|34'), else from `salePriceString`."""
    local = entry.get("salePriceLocal")
    if isinstance(local, str) and local.count("|") == 2:
        _, whole, cents = local.split("|")
        whole = re.sub(r"\D", "", whole)
        cents = re.sub(r"\D", "", cents)
        if whole:
            return float(f"{whole}.{cents or '0'}")
    return to_float(entry.get("salePriceString"))


def _sku_options(sku_attr: str, names: dict[str, str], values: dict[str, str]) -> dict[str, str]:
    """Turn '14:193#Grey;200001036:201441933#0.5m' into {'Color': 'Grey', 'Length': '0.5m'}."""
    options: dict[str, str] = {}
    for part in (sku_attr or "").split(";"):
        ids, _, custom = part.partition("#")
        prop_id, _, value_id = ids.partition(":")
        name = names.get(prop_id)
        if not name:
            continue
        options[name] = custom or values.get(f"{prop_id}:{value_id}") or value_id
    return options


def map_pdp(result: dict, market: Market) -> Product:
    global_data = (result.get("GLOBAL_DATA") or {}).get("globalData") or {}
    pid = str(global_data.get("productId") or (result.get("PRICE") or {}).get("productId") or "")
    title = (result.get("PRODUCT_TITLE") or {}).get("text") or global_data.get("subject")

    # --- prices ---
    price_mod = result.get("PRICE") or {}
    price_map: dict[str, dict] = price_mod.get("skuIdStrPriceInfoMap") or {}
    selected = price_mod.get("targetSkuPriceInfo") or price_map.get(str(price_mod.get("selectedSkuId"))) or {}
    currency = (selected.get("originalPrice") or {}).get("currency") or global_data.get("currencyCode")
    price = _local_price(selected) if selected else None
    original = to_float((selected.get("originalPrice") or {}).get("value"))

    # --- variants ---
    sku_mod = result.get("SKU") or {}
    prop_names: dict[str, str] = {}
    value_names: dict[str, str] = {}
    value_images: dict[str, str] = {}
    for prop in sku_mod.get("skuProperties") or []:
        prop_id = str(prop.get("skuPropertyId"))
        prop_names[prop_id] = prop.get("skuPropertyName") or prop_id
        for value in prop.get("skuPropertyValues") or []:
            key = f"{prop_id}:{value.get('propertyValueIdLong') or value.get('propertyValueId')}"
            value_names[key] = value.get("propertyValueDisplayName") or value.get("propertyValueName") or ""
            if value.get("skuPropertyImagePath"):
                value_images[key] = value["skuPropertyImagePath"]

    variants: list[Variant] = []
    total_stock = 0
    for path in sku_mod.get("skuPaths") or []:
        sku_id = str(path.get("skuIdStr") or path.get("skuId") or "")
        if not sku_id:
            continue
        entry = price_map.get(sku_id) or {}
        image = next(
            (value_images[k] for k in (path.get("path") or "").split(";") if k in value_images),
            None,
        )
        stock = to_int(path.get("skuStock"))
        total_stock += stock or 0
        variants.append(
            Variant(
                sku_id=sku_id,
                options=_sku_options(path.get("skuAttr") or "", prop_names, value_names),
                price=_local_price(entry) if entry else None,
                original_price=to_float((entry.get("originalPrice") or {}).get("value")),
                stock=stock,
                image=absolute_url(image),
            )
        )

    # --- rating, orders ---
    rating_mod = result.get("PC_RATING") or {}
    orders_text = rating_mod.get("otherText")

    # --- shop ---
    shop_mod = result.get("SHOP_CARD_PC") or {}
    seller = shop_mod.get("sellerInfo") or {}
    shop = Shop(
        id=str(seller.get("storeNum") or global_data.get("storeId") or "") or None,
        name=shop_mod.get("storeName") or global_data.get("storeName"),
        url=absolute_url(seller.get("storeURL")),
        positive_feedback_percent=to_float(shop_mod.get("sellerPositiveRate")),
        country=seller.get("countryCompleteName"),
    )

    # --- specs ---
    prop_mod = result.get("PRODUCT_PROP_PC") or {}
    specs: dict[str, str] = {}
    for spec in prop_mod.get("showedProps") or prop_mod.get("outerProps") or []:
        name, value = spec.get("attrName"), spec.get("attrValue")
        if name and value:
            specs[name] = f"{specs[name]}, {value}" if name in specs else value

    # --- shipping (the first delivery option, which the page shows by default) ---
    shipping = None
    ship_mod = result.get("SHIPPING") or {}
    layouts = ship_mod.get("deliveryLayoutInfo") or ship_mod.get("originalLayoutResultList") or []
    if layouts and isinstance(layouts[0], dict):
        biz = layouts[0].get("bizData") or {}
        free = str(biz.get("shippingFee", "")).lower() == "free"
        shipping = Shipping(
            ship_from=biz.get("shipFrom"),
            ship_to=biz.get("shipToCode"),
            cost=0.0 if free else to_float(biz.get("displayAmount")),
            cost_text="Free" if free else None,
            delivery_days_min=to_int(biz.get("deliveryDayMin")),
            delivery_days_max=to_int(biz.get("deliveryDayMax")),
        )

    images = [absolute_url(i) for i in (result.get("HEADER_IMAGE_PC") or {}).get("imagePathList") or []]
    desc_mod = result.get("DESC") or {}
    sold_out = (sku_mod.get("allSkuNotSalable") is True) or (variants and total_stock == 0)

    return Product(
        id=pid,
        url=product_url(pid),
        title=title,
        price=price,
        original_price=original,
        currency=currency or market.currency,
        discount_percent=_discount(price, original),
        image=images[0] if images else absolute_url(global_data.get("image")),
        rating=to_float(rating_mod.get("rating")),
        orders=_orders(orders_text),
        orders_text=orders_text,
        shop=shop,
        available=price is not None and not sold_out,
        images=[i for i in images if i],
        review_count=to_int(rating_mod.get("totalValidNum")),
        positive_feedback_percent=shop.positive_feedback_percent,
        category=global_data.get("categoryPath"),
        stock=total_stock if variants else None,
        variants=variants,
        specs=specs,
        shipping=shipping,
        description_url=desc_mod.get("pcDescUrl") or desc_mod.get("msiteDescUrl"),
    )


def _discount(price: float | None, original: float | None) -> int | None:
    if price is None or not original or original <= price:
        return None
    return round((1 - price / original) * 100)


def _orders(text: Any) -> int | None:
    """Read '50,000+ sold' as 50000. Return None for text without a number."""
    if not isinstance(text, str):
        return None
    match = re.search(r"([\d,.]+)\s*([kK])?", text)
    if not match:
        return None
    number = to_float(match.group(1).replace(",", ""))
    if number is None:
        return None
    return int(number * 1000) if match.group(2) else int(number)


_BLOCKS = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "div")


def _has_block_child(node: Any) -> bool:
    for child in node.iter(include_text=False):
        if child.tag in _BLOCKS or _has_block_child(child):
            return True
    return False


def description_text(html: str) -> str:
    """Turn the description HTML into plain text, one block per line."""
    tree = HTMLParser(html)
    for node in tree.css("script, style"):
        node.decompose()
    lines: list[str] = []
    for node in tree.css(", ".join(_BLOCKS)):
        if _has_block_child(node):
            continue  # Only leaf blocks, so text is not repeated.
        text = " ".join(node.text(separator=" ").split())
        if text and (not lines or lines[-1] != text):
            lines.append(text)
    if not lines:
        body = tree.body or tree.root
        text = " ".join(body.text(separator=" ").split()) if body else ""
        return text
    return "\n".join(lines)
