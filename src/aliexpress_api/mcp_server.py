"""MCP tools for agents. They call the same service as the REST endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .backends.base import SearchQuery
from .errors import AliExpressError
from .models import Sort
from .service import AllBackendsFailed, Service

INSTRUCTIONS = """Search AliExpress and read product details.
Use search_aliexpress to find products, then get_aliexpress_product for full detail of one product.
Prices are in the currency of the request. AliExpress prices change by ship-to country.
Calls are rate-limited to avoid AliExpress anti-bot blocks. Do not send many calls in parallel."""


def build_mcp(service: Service) -> FastMCP:
    mcp = FastMCP("aliexpress", instructions=INSTRUCTIONS)

    def fail(exc: AliExpressError) -> ToolError:
        detail = exc.message
        if isinstance(exc, AllBackendsFailed):
            detail += ": " + "; ".join(exc.attempts)
        return ToolError(detail)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def search_aliexpress(
        query: Annotated[str, Field(description="Search words, for example 'usb c cable 100w'.")],
        page: Annotated[int, Field(ge=1, le=60)] = 1,
        page_size: Annotated[int, Field(ge=1, le=50)] = 20,
        sort: Sort = "relevance",
        min_price: Annotated[float | None, Field(ge=0)] = None,
        max_price: Annotated[float | None, Field(ge=0)] = None,
        currency: Annotated[str | None, Field(description="ISO currency code, for example AUD.")] = None,
        country: Annotated[str | None, Field(description="Ship-to country code, for example AU.")] = None,
    ) -> dict[str, Any]:
        """Search AliExpress products. Returns ID, title, price, rating and orders for each result."""
        try:
            response = await service.search(
                SearchQuery(query, page, page_size, sort, min_price, max_price),
                service.market(currency, country, None),
            )
        except AliExpressError as exc:
            raise fail(exc) from exc
        return response.model_dump(mode="json", exclude_none=True)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def get_aliexpress_product(
        product: Annotated[str, Field(description="AliExpress product URL or numeric product ID.")],
        include_description: Annotated[
            bool, Field(description="Add the seller's description text. Slower: it loads the product page.")
        ] = True,
        currency: Annotated[str | None, Field(description="ISO currency code, for example AUD.")] = None,
        country: Annotated[str | None, Field(description="Ship-to country code, for example AU.")] = None,
    ) -> dict[str, Any]:
        """Full detail of one product: price, variants with prices and stock, specs, shipping, shop, rating
        and (by default) the description."""
        try:
            response = await service.product(
                product, service.market(currency, country, None), description=include_description
            )
        except AliExpressError as exc:
            raise fail(exc) from exc
        return response.model_dump(mode="json", exclude_none=True)

    return mcp
