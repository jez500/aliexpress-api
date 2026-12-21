"""The JSON shapes the service returns. Every backend maps its data to these."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

Source = Literal["affiliate", "scrape", "browser"]
Sort = Literal["relevance", "orders", "price_asc", "price_desc", "newest"]


class Market(BaseModel):
    """Who the prices are for. AliExpress prices change by country and currency."""

    currency: str
    country: str
    language: str

    def key(self) -> str:
        return f"{self.currency}:{self.country}:{self.language}"


class Shop(BaseModel):
    id: str | None = None
    name: str | None = None
    url: str | None = None
    positive_feedback_percent: float | None = None
    country: str | None = None


class Variant(BaseModel):
    """One SKU: a single combination of options, such as colour and size."""

    sku_id: str
    options: dict[str, str] = Field(default_factory=dict)
    price: float | None = None
    original_price: float | None = None
    stock: int | None = None
    image: str | None = None


class Shipping(BaseModel):
    ship_from: str | None = None
    ship_to: str | None = None
    cost: float | None = None
    cost_text: str | None = None
    delivery_days_min: int | None = None
    delivery_days_max: int | None = None


class ProductSummary(BaseModel):
    """A product as it appears in search results."""

    id: str
    url: str
    title: str | None = None
    price: float | None = None
    original_price: float | None = None
    currency: str | None = None
    discount_percent: int | None = None
    image: str | None = None
    rating: float | None = None
    orders: int | None = None
    orders_text: str | None = None
    shop: Shop | None = None
    affiliate_url: str | None = None


class Product(ProductSummary):
    """Full product detail."""

    available: bool = True
    images: list[str] = Field(default_factory=list)
    video_url: str | None = None
    review_count: int | None = None
    positive_feedback_percent: float | None = None
    category: str | None = None
    stock: int | None = None
    variants: list[Variant] = Field(default_factory=list)
    specs: dict[str, str] = Field(default_factory=dict)
    shipping: Shipping | None = None
    description: str | None = Field(None, description="Plain text. Only with include=description.")
    description_url: str | None = None


class Meta(BaseModel):
    source: Source
    market: Market
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    cached: bool = False
    warnings: list[str] = Field(default_factory=list)


class SearchResponse(BaseModel):
    query: str
    page: int
    page_size: int
    total_results: int | None = None
    items: list[ProductSummary]
    meta: Meta


class ProductResponse(BaseModel):
    product: Product
    meta: Meta


class ErrorResponse(BaseModel):
    error: str
    detail: str
    attempts: list[str] = Field(default_factory=list)
