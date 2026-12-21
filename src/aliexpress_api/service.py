"""Picks a backend for each request, falls back to the next one, and caches results."""

from __future__ import annotations

import logging
from collections.abc import Awaitable

from .backends.affiliate import AffiliateBackend
from .backends.base import Backend, SearchQuery
from .backends.browser import BrowserBackend
from .backends.scrape import ScrapeBackend
from .cache import Cache
from .config import Settings
from .errors import AliExpressError, Blocked, InvalidInput, NotConfigured, NotFound
from .ids import product_id
from .models import Market, Meta, ProductResponse, SearchResponse, Source

log = logging.getLogger(__name__)

BACKEND_NAMES: tuple[Source, ...] = ("affiliate", "scrape", "browser")


class AllBackendsFailed(AliExpressError):
    """No backend could answer. `attempts` says what happened with each one."""

    def __init__(self, what: str, errors: list[AliExpressError]):
        self.errors = errors
        self.attempts = [f"{e.backend or '?'}: {e.message}" for e in errors]
        super().__init__(f"{what} failed with every backend")
        kinds = {type(e) for e in errors}
        if errors and kinds <= {NotFound, NotConfigured} and NotFound in kinds:
            self.status = NotFound.status
        elif errors and kinds == {NotConfigured}:
            self.status = NotConfigured.status
        elif Blocked in kinds:
            self.status = Blocked.status
        else:
            self.status = AliExpressError.status


async def _attempt[T](backend: Backend, call: Awaitable[T]) -> tuple[T | None, AliExpressError | None]:
    """Run one backend call. Return (result, None) or (None, error).

    An unexpected exception becomes an AliExpressError, so that a bug or an outage
    in one backend does not stop the fallback to the next one.
    """
    try:
        return await call, None
    except AliExpressError as exc:
        error = exc
    except Exception as exc:
        log.exception("unexpected error in the %s backend", backend.name)
        error = AliExpressError(f"unexpected error: {type(exc).__name__}: {exc}")
    error.backend = error.backend or backend.name
    log.info("%s backend failed: %s", backend.name, error.message)
    return None, error


class Service:
    def __init__(self, settings: Settings, cache: Cache, backends: dict[str, Backend] | None = None):
        self.settings = settings
        self.cache = cache
        self.backends: dict[str, Backend] = backends or {
            "affiliate": AffiliateBackend(settings),
            "scrape": ScrapeBackend(settings),
            "browser": BrowserBackend(settings),
        }

    async def close(self) -> None:
        for backend in self.backends.values():
            await backend.close()
        self.cache.close()

    def market(self, currency: str | None, country: str | None, language: str | None) -> Market:
        return Market(
            currency=(currency or self.settings.currency).upper(),
            country=(country or self.settings.country).upper(),
            language=(language or self.settings.language).upper(),
        )

    def _order(self, configured: list[str], source: str | None) -> list[Backend]:
        if source:
            if source not in self.backends:
                raise InvalidInput(f"unknown source {source!r}. Use one of: {', '.join(self.backends)}")
            names = [source]
        else:
            names = configured
        return [self.backends[name] for name in names if name in self.backends]

    def status(self) -> dict:
        report = {}
        for name, backend in self.backends.items():
            entry: dict = {"enabled": backend.enabled}
            cooldown = getattr(backend, "_cooldown", None)
            if cooldown is not None and cooldown.active:
                entry["paused_for_seconds"] = cooldown.remaining
                entry["paused_reason"] = cooldown.reason
            report[name] = entry
        return report

    # ------------------------------------------------------------------ search

    async def search(self, query: SearchQuery, market: Market, source: str | None = None) -> SearchResponse:
        if not query.query.strip():
            raise InvalidInput("the search query is empty")
        key = f"search:{source or '*'}:{market.key()}:{query.key()}"
        if cached := await self.cache.get(key):
            response = SearchResponse.model_validate(cached)
            response.meta.cached = True
            return response

        errors: list[AliExpressError] = []
        warnings: list[str] = []
        for backend in self._order(self.settings.search_backends, source):
            if not backend.enabled:
                errors.append(
                    NotConfigured(f"the {backend.name} backend is not configured", backend=backend.name)
                )
                continue
            page, error = await _attempt(backend, backend.search(query, market))
            if error is not None:
                errors.append(error)
                warnings.append(f"{backend.name}: {error.message}")
                continue
            if not page.items and source is None and backend is not self._last(self.settings.search_backends):
                # The Affiliate API knows only affiliate products, so an empty answer may be partial.
                warnings.append(f"{backend.name}: no results, tried the next backend")
                continue
            response = SearchResponse(
                query=query.query,
                page=query.page,
                page_size=query.page_size,
                total_results=page.total_results,
                items=page.items,
                meta=Meta(source=backend.name, market=market, warnings=warnings),
            )
            await self.cache.set(key, response.model_dump(mode="json"), self.settings.cache_ttl_search)
            return response
        raise AllBackendsFailed("search", errors)

    def _last(self, names: list[str]) -> Backend | None:
        enabled = [self.backends[n] for n in names if n in self.backends and self.backends[n].enabled]
        return enabled[-1] if enabled else None

    # ----------------------------------------------------------------- product

    async def product(
        self,
        value: str,
        market: Market,
        *,
        description: bool = False,
        source: str | None = None,
    ) -> ProductResponse:
        pid = product_id(value)
        key = f"product:{source or '*'}:{pid}:{market.key()}:{int(description)}"
        if cached := await self.cache.get(key):
            response = ProductResponse.model_validate(cached)
            response.meta.cached = True
            return response

        order = self._order(self.settings.product_backends, source)
        browser = self.backends.get("browser")
        if description and source is None and browser is not None and browser.enabled:
            # Only the browser backend can read the description. Try it first.
            order = [browser] + [b for b in order if b is not browser]

        errors: list[AliExpressError] = []
        warnings: list[str] = []
        for backend in order:
            if not backend.enabled:
                errors.append(
                    NotConfigured(f"the {backend.name} backend is not configured", backend=backend.name)
                )
                continue
            product, error = await _attempt(backend, backend.product(pid, market, description=description))
            if error is not None:
                errors.append(error)
                warnings.append(f"{backend.name}: {error.message}")
                continue
            if description and product.description is None:
                warnings.append(
                    "description not available: it needs the browser backend (set BROWSER_CDP_URL)"
                    if not (browser and browser.enabled)
                    else "description not available from this source"
                )
            response = ProductResponse(
                product=product, meta=Meta(source=backend.name, market=market, warnings=warnings)
            )
            ttl = self.settings.cache_ttl_product
            await self.cache.set(key, response.model_dump(mode="json"), ttl)
            return response
        raise AllBackendsFailed(f"product {pid}", errors)
