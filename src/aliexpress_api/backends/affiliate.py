"""The official AliExpress Affiliate API (Open Platform).

It needs an app key, an app secret and a tracking ID. It returns product-level prices
(not one price per variant), and it knows only products in the affiliate program.
It returns no description.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import time
from typing import Any

import httpx

from ..config import Settings
from ..errors import AliExpressError, Blocked, NotConfigured, NotFound
from ..ids import absolute_url, product_url
from ..models import Market, Product, ProductSummary, Shop
from ..ratelimit import Pacer
from .base import Backend, SearchPage, SearchQuery, to_float, to_int

log = logging.getLogger(__name__)

_SORT = {
    "relevance": None,
    "orders": "LAST_VOLUME_DESC",
    "price_asc": "SALE_PRICE_ASC",
    "price_desc": "SALE_PRICE_DESC",
    "newest": None,
}
_BAN = re.compile(r"ban will last (\d+) second", re.I)
_RATE_LIMIT_RETRIES = 2


def sign(secret: str, params: dict[str, str]) -> str:
    """The HMAC-SHA256 signature that the Open Platform (IOP) gateway checks."""
    payload = "".join(f"{name}{params[name]}" for name in sorted(params))
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest().upper()


class AffiliateBackend(Backend):
    name = "affiliate"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self._client = client or httpx.AsyncClient(timeout=20)
        self._pacer = Pacer(settings.affiliate_min_interval)

    @property
    def enabled(self) -> bool:
        return self.settings.affiliate_enabled

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ calls

    async def call(self, method: str, params: dict[str, Any]) -> dict:
        """One signed call. Waits out a short rate-limit ban and retries."""
        if not self.enabled:
            raise NotConfigured(
                "the Affiliate API needs AE_APP_KEY, AE_APP_SECRET and AE_TRACKING_ID", backend=self.name
            )
        for attempt in range(_RATE_LIMIT_RETRIES + 1):
            body = self._signed(method, params)
            async with self._pacer:
                try:
                    response = await self._client.post(
                        self.settings.affiliate_endpoint,
                        data=body,
                        headers={"Accept": "application/json"},
                    )
                except httpx.HTTPError as exc:
                    raise AliExpressError(f"Affiliate API request failed: {exc}", backend=self.name) from exc
            if response.status_code >= 400:
                raise AliExpressError(
                    f"Affiliate API returned HTTP {response.status_code}", backend=self.name
                )
            data = response.json()
            error = data.get("error_response")
            if not error:
                return data
            if error.get("code") == "ApiCallLimit" and attempt < _RATE_LIMIT_RETRIES:
                match = _BAN.search(f"{error.get('msg', '')} {error.get('sub_msg', '')}")
                wait = (int(match.group(1)) if match else 1) + 0.5
                log.info("Affiliate API rate limit, waiting %.1fs", wait)
                await asyncio.sleep(wait)
                continue
            message = error.get("sub_msg") or error.get("msg") or "unknown error"
            if error.get("code") == "ApiCallLimit":
                raise Blocked(f"Affiliate API rate limit: {message}", backend=self.name)
            raise AliExpressError(
                f"Affiliate API error {error.get('code', '?')}: {message}", backend=self.name
            )
        raise AliExpressError("Affiliate API rate limit retries exhausted", backend=self.name)

    def _signed(self, method: str, params: dict[str, Any]) -> dict[str, str]:
        full = {
            "app_key": self.settings.affiliate_app_key,
            "method": method,
            "sign_method": "sha256",
            "timestamp": str(int(time.time() * 1000)),
            "format": "json",
            "v": "2.0",
            "tracking_id": self.settings.affiliate_tracking_id,
        }
        full.update({k: str(v) for k, v in params.items() if v is not None and v != ""})
        full["sign"] = sign(self.settings.affiliate_app_secret, full)
        return full

    @staticmethod
    def _result(data: dict, response_key: str) -> dict:
        resp = (data.get(response_key) or {}).get("resp_result") or {}
        code = str(resp.get("resp_code", "200"))
        if code != "200":
            raise AliExpressError(
                f"Affiliate API error {code}: {resp.get('resp_msg', 'unknown')}", backend="affiliate"
            )
        return resp.get("result") or {}

    # ------------------------------------------------------------- operations

    async def search(self, query: SearchQuery, market: Market) -> SearchPage:
        params = {
            "keywords": query.query,
            "page_no": query.page,
            "page_size": min(max(query.page_size, 1), 50),
            "sort": _SORT.get(query.sort),
            # The API takes price filters in the smallest unit (cents).
            "min_sale_price": int(query.min_price * 100) if query.min_price is not None else None,
            "max_sale_price": int(query.max_price * 100) if query.max_price is not None else None,
            "target_currency": market.currency,
            "target_language": market.language,
            "ship_to_country": market.country,
        }
        data = await self.call("aliexpress.affiliate.product.query", params)
        result = self._result(data, "aliexpress_affiliate_product_query_response")
        raw = _products(result)
        return SearchPage(
            items=[map_summary(p, market) for p in raw],
            total_results=to_int(result.get("total_record_count")),
        )

    async def product(self, pid: str, market: Market, *, description: bool = False) -> Product:
        params = {
            "product_ids": pid,
            "target_currency": market.currency,
            "target_language": market.language,
            "country": market.country,
        }
        data = await self.call("aliexpress.affiliate.productdetail.get", params)
        result = self._result(data, "aliexpress_affiliate_productdetail_get_response")
        raw = _products(result)
        if not raw:
            raise NotFound(
                f"the Affiliate API does not know product {pid} (removed, or not in the affiliate program)",
                backend=self.name,
            )
        return map_product(raw[0], market)


def _products(result: dict) -> list[dict]:
    products = result.get("products") or {}
    if isinstance(products, dict):
        products = products.get("product") or []
    return [p for p in products if isinstance(p, dict)]


def _string_list(value: Any) -> list[str]:
    if isinstance(value, dict):
        value = value.get("string") or []
    if isinstance(value, str):
        value = [value]
    return [v for v in (value or []) if isinstance(v, str) and v]


def _price(raw: dict, field: str, market: Market) -> tuple[float | None, str | None]:
    """Prefer the target_* price, which is in the requested currency."""
    for name in (f"target_{field}", field):
        value = to_float(raw.get(name))
        if value is not None:
            return value, raw.get(f"{name}_currency") or None
    return None, None


def map_summary(raw: dict, market: Market) -> ProductSummary:
    pid = str(raw.get("product_id"))
    price, currency = _price(raw, "sale_price", market)
    original, _ = _price(raw, "original_price", market)
    return ProductSummary(
        id=pid,
        url=product_url(pid),
        title=raw.get("product_title"),
        price=price,
        original_price=original,
        currency=currency or market.currency,
        discount_percent=to_int(raw.get("discount")),
        image=absolute_url(raw.get("product_main_image_url")),
        orders=to_int(raw.get("lastest_volume")),
        shop=Shop(
            id=str(raw["shop_id"]) if raw.get("shop_id") else None,
            name=raw.get("shop_name"),
            url=absolute_url(raw.get("shop_url")),
        ),
        affiliate_url=raw.get("promotion_link"),
    )


def map_product(raw: dict, market: Market) -> Product:
    summary = map_summary(raw, market)
    images = [summary.image] if summary.image else []
    images += [absolute_url(u) for u in _string_list(raw.get("product_small_image_urls")) if u not in images]
    category = raw.get("second_level_category_name") or raw.get("first_level_category_name")
    return Product(
        **summary.model_dump(),
        available=summary.price is not None,
        images=[i for i in images if i],
        video_url=raw.get("product_video_url") or None,
        positive_feedback_percent=to_float(raw.get("evaluate_rate")),
        category=category,
    )
