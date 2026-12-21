"""REST endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse

from . import pricebuddy
from .backends.base import SearchQuery
from .models import ProductResponse, SearchResponse, Sort, Source
from .service import Service

router = APIRouter()


def get_service(request: Request) -> Service:
    return request.app.state.service


ServiceDep = Annotated[Service, Depends(get_service)]
Currency = Annotated[
    str | None, Query(description="ISO currency code, for example AUD. Default: AE_CURRENCY.")
]
Country = Annotated[
    str | None, Query(description="Ship-to country code, for example AU. Default: AE_COUNTRY.")
]
Language = Annotated[str | None, Query(description="Language code, for example EN. Default: AE_LANGUAGE.")]
SourceParam = Annotated[
    Source | None, Query(description="Use only this backend. Default: try them in order.")
]


@router.get("/health", tags=["service"])
async def health(service: ServiceDep) -> dict:
    """Liveness and backend status. Does not call AliExpress."""
    return {"status": "ok", "backends": service.status()}


@router.get("/search", response_model=SearchResponse, response_model_exclude_none=True, tags=["aliexpress"])
async def search(
    service: ServiceDep,
    q: Annotated[str, Query(min_length=1, max_length=200, description="Search words.")],
    page: Annotated[int, Query(ge=1, le=60)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
    sort: Sort = "relevance",
    min_price: Annotated[float | None, Query(ge=0)] = None,
    max_price: Annotated[float | None, Query(ge=0)] = None,
    currency: Currency = None,
    country: Country = None,
    language: Language = None,
    source: SourceParam = None,
) -> SearchResponse:
    """Search AliExpress products."""
    query = SearchQuery(q, page, page_size, sort, min_price, max_price)
    return await service.search(query, service.market(currency, country, language), source)


async def _product(
    service: Service,
    value: str,
    include: str | None,
    currency: str | None,
    country: str | None,
    language: str | None,
    source: str | None,
) -> ProductResponse:
    parts = {p.strip().lower() for p in (include or "").split(",") if p.strip()}
    return await service.product(
        value,
        service.market(currency, country, language),
        description="description" in parts,
        source=source,
    )


@router.get("/product", response_model=ProductResponse, response_model_exclude_none=True, tags=["aliexpress"])
async def product_by_url(
    service: ServiceDep,
    url: Annotated[str, Query(description="AliExpress product URL or numeric ID.")],
    include: Annotated[str | None, Query(description="Use 'description' to add the description.")] = None,
    currency: Currency = None,
    country: Country = None,
    language: Language = None,
    source: SourceParam = None,
) -> ProductResponse:
    """Product detail, by URL or ID in the query string."""
    return await _product(service, url, include, currency, country, language, source)


@router.get(
    "/product/{product_id}",
    response_model=ProductResponse,
    response_model_exclude_none=True,
    tags=["aliexpress"],
)
async def product_by_id(
    service: ServiceDep,
    product_id: str,
    include: Annotated[str | None, Query(description="Use 'description' to add the description.")] = None,
    currency: Currency = None,
    country: Country = None,
    language: Language = None,
    source: SourceParam = None,
) -> ProductResponse:
    """Product detail, by numeric ID."""
    return await _product(service, product_id, include, currency, country, language, source)


@router.get("/pricebuddy", response_class=HTMLResponse, tags=["price trackers"])
async def pricebuddy_page(
    service: ServiceDep,
    url: Annotated[str, Query(description="AliExpress product URL or numeric ID.")],
    currency: Currency = None,
    country: Country = None,
    language: Language = None,
) -> HTMLResponse:
    """A small HTML product page with Schema.org JSON-LD, for PriceBuddy's "Custom fetch API"."""
    response = await service.product(url, service.market(currency, country, language))
    return HTMLResponse(pricebuddy.render(response.product))
