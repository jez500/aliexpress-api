"""The interface every backend implements."""

from __future__ import annotations

from dataclasses import dataclass

from ..models import Market, Product, ProductSummary, Sort, Source


@dataclass(frozen=True)
class SearchQuery:
    query: str
    page: int = 1
    page_size: int = 20
    sort: Sort = "relevance"
    min_price: float | None = None
    max_price: float | None = None

    def key(self) -> str:
        return (
            f"{self.query.lower()}|{self.page}|{self.page_size}|{self.sort}|{self.min_price}|{self.max_price}"
        )


@dataclass
class SearchPage:
    items: list[ProductSummary]
    total_results: int | None


class Backend:
    """A data source. A backend that cannot do an operation raises NotConfigured."""

    name: Source

    @property
    def enabled(self) -> bool:
        return True

    async def search(self, query: SearchQuery, market: Market) -> SearchPage:
        from ..errors import NotConfigured

        raise NotConfigured(f"the {self.name} backend does not support search", backend=self.name)

    async def product(self, pid: str, market: Market, *, description: bool = False) -> Product:
        from ..errors import NotConfigured

        raise NotConfigured(f"the {self.name} backend does not support product detail", backend=self.name)

    async def close(self) -> None:
        return None


def to_float(value: object) -> float | None:
    """Parse '12.34', '12,34', 12.34 or 'US $12.34' into a float."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = "".join(ch for ch in str(value) if ch.isdigit() or ch in ".,")
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def to_int(value: object) -> int | None:
    """Parse 1234, '1234', '1,234' or '97%' into an int. Text like '60K+ sold' returns None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip().rstrip("%").replace(",", "")
    try:
        return int(float(text))
    except ValueError:
        return None
