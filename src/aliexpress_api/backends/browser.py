"""Product detail through a real browser, connected over CDP.

Product pages load their data with JavaScript from a signed internal endpoint
(`mtop.aliexpress.pdp.pc.query`). The anti-bot system blocks plain HTTP calls to it,
so this backend loads the page in a real browser and reads the page's own response.
The browser runs in a separate container (for example browserless/chromium).
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..errors import AliExpressError, Blocked, NotConfigured
from ..models import Market, Product
from ..ratelimit import Cooldown, Pacer
from .base import Backend
from .pdp import check_ret, description_text, is_token_retry, map_pdp, parse_mtop_body
from .scrape import market_cookie

log = logging.getLogger(__name__)

_PDP_PATH = "/h5/mtop.aliexpress.pdp.pc.query/"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/143.0.0.0 Safari/537.36"
)
_TIMEZONES = {
    "AU": "Australia/Sydney",
    "US": "America/New_York",
    "GB": "Europe/London",
    "DE": "Europe/Berlin",
    "FR": "Europe/Paris",
    "ES": "Europe/Madrid",
    "IT": "Europe/Rome",
    "NL": "Europe/Amsterdam",
    "CA": "America/Toronto",
    "NZ": "Pacific/Auckland",
    "JP": "Asia/Tokyo",
    "KR": "Asia/Seoul",
    "BR": "America/Sao_Paulo",
    "MX": "America/Mexico_City",
    "PL": "Europe/Warsaw",
}


def _browser_user_agent(version: str) -> str:
    """A desktop Chrome user agent with the real browser's major version.

    Headless Chrome sends "HeadlessChrome" in its user agent. A user agent whose version
    differs from the browser's client hints may also look like a bot, so keep them the same.
    """
    major = (version or "").split(".")[0] or "143"
    return (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def is_punish_url(url: str) -> bool:
    lowered = url.lower()
    return "_____tmd_____" in lowered or "/punish" in lowered or "x5secdata" in lowered


class BrowserBackend(Backend):
    name = "browser"

    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self._pacer = Pacer(settings.browser_min_interval, jitter=2.0)
        self._cooldown = Cooldown(settings.block_cooldown)
        self._http = http or httpx.AsyncClient(timeout=20, follow_redirects=True)
        self._playwright = None
        self._browser = None
        self._start_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.browser_enabled

    async def _connect(self):
        async with self._start_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            from playwright.async_api import async_playwright

            try:
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.connect_over_cdp(
                    self.settings.browser_cdp_url, timeout=15000
                )
            except Exception as exc:
                raise AliExpressError(f"cannot connect to the browser: {exc}", backend=self.name) from exc
            return self._browser

    async def close(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        if self._playwright is not None:
            await self._playwright.stop()
        await self._http.aclose()

    async def product(self, pid: str, market: Market, *, description: bool = False) -> Product:
        if not self.enabled:
            raise NotConfigured("the browser backend needs BROWSER_CDP_URL", backend=self.name)
        if self._cooldown.active:
            raise Blocked(
                f"the browser backend is paused for {self._cooldown.remaining}s after a block "
                f"({self._cooldown.reason})",
                backend=self.name,
            )
        async with self._pacer:
            try:
                data = await self._load(pid, market)
                result = check_ret(data, pid)
            except Blocked as exc:
                self._cooldown.trip(exc.message)
                raise
        product = map_pdp(result, market)
        if not product.id:
            product.id = pid
        if description and product.description_url:
            product.description = await self.description(product.description_url)
        return product

    async def description(self, url: str) -> str | None:
        """Fetch the description page. AliExpress signs its URL, so a plain request works."""
        host = (urlsplit(url).hostname or "").lower()
        if not (host.endswith("aliexpress-media.com") or host.endswith("aliexpress.com")):
            log.warning("description URL on unexpected host %s, skipped", host)
            return None
        try:
            response = await self._http.get(url, headers={"User-Agent": _USER_AGENT})
        except httpx.HTTPError as exc:
            log.warning("description fetch failed: %s", exc)
            return None
        if response.status_code >= 400:
            log.warning("description fetch returned HTTP %s", response.status_code)
            return None
        return description_text(response.text) or None

    async def _load(self, pid: str, market: Market) -> dict:
        """Open the product page in a fresh context and return its product data."""
        browser = await self._connect()
        timeout = self.settings.browser_timeout
        context = await browser.new_context(
            user_agent=_browser_user_agent(browser.version),
            locale=f"{market.language.lower()}-{market.country.upper()}",
            timezone_id=_TIMEZONES.get(market.country.upper(), "UTC"),
            viewport={"width": 1440, "height": 900},
        )
        try:
            await context.add_cookies(
                [
                    {
                        "name": "aep_usuc_f",
                        "value": market_cookie(market),
                        "domain": ".aliexpress.com",
                        "path": "/",
                    }
                ]
            )
            page = await context.new_page()
            found: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

            async def on_response(response) -> None:
                if found.done() or _PDP_PATH not in urlsplit(response.url).path:
                    return
                if response.status == 429:
                    found.set_exception(Blocked("product data call returned HTTP 429", backend=self.name))
                    return
                try:
                    data = parse_mtop_body(await response.text())
                except Exception as exc:  # noqa: BLE001 - the page may retry
                    log.debug("product data response not readable: %s", exc)
                    return
                if is_token_retry(data):
                    return
                if not found.done():
                    found.set_result(data)

            page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
            response = await page.goto(
                f"https://www.aliexpress.com/item/{pid}.html",
                wait_until="domcontentloaded",
                timeout=timeout * 1000,
            )
            if response is not None and response.status == 429:
                raise Blocked("product page returned HTTP 429", backend=self.name)
            if response is not None and response.status == 404:
                from ..errors import NotFound

                raise NotFound(f"product {pid} not found (HTTP 404)", backend=self.name)

            deadline = asyncio.get_running_loop().time() + timeout
            while not found.done():
                if is_punish_url(page.url):
                    raise Blocked("product page redirected to an anti-bot page", backend=self.name)
                if asyncio.get_running_loop().time() > deadline:
                    raise AliExpressError(
                        f"product data did not load within {timeout:.0f}s (page: {page.url})",
                        backend=self.name,
                    )
                await asyncio.sleep(0.25)
            return found.result()
        finally:
            await context.close()
