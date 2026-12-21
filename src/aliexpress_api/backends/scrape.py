"""Search without a key or a browser.

The search page (/w/wholesale-<query>.html) is server-rendered and embeds its
product list as JSON in `_init_data_`. A plain HTTP client with a Chrome TLS
fingerprint (curl_cffi) can read it. Product pages are different: they ship
empty and load their data with JavaScript, so this backend does not do product detail.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from curl_cffi.requests import AsyncSession

from ..config import Settings
from ..errors import AliExpressError, Blocked, NotConfigured
from ..ids import absolute_url, product_url
from ..models import Market, ProductSummary
from ..ratelimit import Cooldown, Pacer
from .base import Backend, SearchPage, SearchQuery, to_float, to_int

log = logging.getLogger(__name__)

_SORT = {
    "relevance": None,
    "orders": "total_tranpro_desc",
    "price_asc": "price_asc",
    "price_desc": "price_desc",
    "newest": "create_desc",
}
_INIT_DATA = re.compile(r"_init_data_\s*=\s*\{\s*data:\s*")
_BLOCK_MARKERS = ("_____tmd_____", "x5secdata", "rgv587_flag", "/punish?")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/143.0.0.0 Safari/537.36"
)


def market_cookie(market: Market) -> str:
    """The `aep_usuc_f` cookie: AliExpress reads ship-to country, currency and locale from it."""
    locale = f"{market.language.lower()}_{market.country.upper()}"
    return f"site=glo&c_tp={market.currency}&region={market.country}&b_locale={locale}"


def is_block_page(html: str) -> bool:
    head = html[:20000].lower()
    return any(marker in head for marker in _BLOCK_MARKERS)


def extract_init_data(html: str) -> dict | None:
    match = _INIT_DATA.search(html)
    if not match:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html, match.end())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _find(obj: Any, key: str) -> Iterator[Any]:
    if isinstance(obj, dict):
        if key in obj:
            yield obj[key]
        for value in obj.values():
            yield from _find(value, key)
    elif isinstance(obj, list):
        for value in obj:
            yield from _find(value, key)


def parse_search(html: str, market: Market) -> SearchPage:
    """Read products and the result count out of a search page."""
    data = extract_init_data(html)
    if data is None:
        if is_block_page(html):
            raise Blocked("AliExpress returned an anti-bot page for the search", backend="scrape")
        raise AliExpressError(
            f"no product data in the search page ({len(html)} characters of HTML)", backend="scrape"
        )

    item_list = next((v for v in _find(data, "itemList") if isinstance(v, dict)), {})
    raw_items = item_list.get("content") or []
    page_info = next((v for v in _find(data, "pageInfo") if isinstance(v, dict)), {})

    items: list[ProductSummary] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = parse_item(raw, market)
        if item is None or item.id in seen:
            continue
        seen.add(item.id)
        items.append(item)
    return SearchPage(items=items, total_results=to_int(page_info.get("totalResults")))


def parse_item(raw: dict, market: Market) -> ProductSummary | None:
    pid = str(raw.get("productId") or raw.get("redirectedId") or "")
    if not pid.isdigit():
        return None
    title = raw.get("title") or {}
    if isinstance(title, dict):
        title = title.get("displayTitle") or title.get("seoTitle")
    prices = raw.get("prices") or {}
    sale = prices.get("salePrice") or {}
    original = prices.get("originalPrice") or {}
    evaluation = raw.get("evaluation") or {}
    trade = raw.get("trade") or {}
    image = raw.get("image") or {}
    return ProductSummary(
        id=pid,
        url=product_url(pid),
        title=title or None,
        price=to_float(sale.get("minPrice")),
        original_price=to_float(original.get("minPrice")),
        currency=sale.get("currencyCode") or market.currency,
        discount_percent=to_int(sale.get("discount")),
        image=absolute_url(image.get("imgUrl")),
        rating=to_float(evaluation.get("starRating")),
        orders=to_int(trade.get("realTradeCount")),
        orders_text=trade.get("tradeDesc"),
    )


class ScrapeBackend(Backend):
    name = "scrape"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._pacer = Pacer(settings.scrape_min_interval, jitter=1.5)
        self._cooldown = Cooldown(settings.block_cooldown)
        self._session: AsyncSession | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.scrape_enabled

    def _get_session(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(
                impersonate=self.settings.scrape_impersonate,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Referer": "https://www.aliexpress.com/",
                },
                timeout=30,
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def search(self, query: SearchQuery, market: Market) -> SearchPage:
        if not self.enabled:
            raise NotConfigured("the scrape backend is turned off (SCRAPE_ENABLED=false)", backend=self.name)
        if self._cooldown.active:
            raise Blocked(
                f"the scrape backend is paused for {self._cooldown.remaining}s after a block "
                f"({self._cooldown.reason})",
                backend=self.name,
            )
        slug = quote(query.query.strip().replace(" ", "-"), safe="-")
        url = f"https://www.aliexpress.com/w/wholesale-{slug}.html"
        params: dict[str, str] = {"page": str(max(1, query.page))}
        if sort := _SORT.get(query.sort):
            params["sortType"] = sort
        if query.min_price is not None:
            params["minPrice"] = str(query.min_price)
        if query.max_price is not None:
            params["maxPrice"] = str(query.max_price)

        locale = f"{market.language.lower()}-{market.country.upper()}"
        session = self._get_session()
        async with self._pacer:
            try:
                response = await session.get(
                    url,
                    params=params,
                    cookies={"aep_usuc_f": market_cookie(market)},
                    headers={"Accept-Language": f"{locale},{market.language.lower()};q=0.9"},
                )
            except Exception as exc:  # curl_cffi raises several types
                raise AliExpressError(f"search request failed: {exc}", backend=self.name) from exc

        if response.status_code == 429:
            self._cooldown.trip("HTTP 429")
            raise Blocked("AliExpress rate-limited the search (HTTP 429)", backend=self.name)
        if response.status_code >= 400:
            raise AliExpressError(f"search page returned HTTP {response.status_code}", backend=self.name)
        try:
            page = parse_search(response.text, market)
        except Blocked:
            self._cooldown.trip("anti-bot page")
            raise
        # The search page has no page-size option. It returns about 60 items.
        page.items = page.items[: query.page_size]
        return page
