"""Settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    # --- Market defaults. Each request can override them. ---
    currency: str = Field("USD", alias="AE_CURRENCY")
    country: str = Field("US", alias="AE_COUNTRY")
    language: str = Field("EN", alias="AE_LANGUAGE")

    # --- Access control for this service. Empty means no key is needed. ---
    api_key: str = Field("", alias="API_KEY")

    # --- Official Affiliate API. All three must be set to enable it. ---
    affiliate_app_key: str = Field("", alias="AE_APP_KEY")
    affiliate_app_secret: str = Field("", alias="AE_APP_SECRET")
    affiliate_tracking_id: str = Field("", alias="AE_TRACKING_ID")
    affiliate_endpoint: str = Field("https://api-sg.aliexpress.com/sync", alias="AE_AFFILIATE_ENDPOINT")
    affiliate_min_interval: float = Field(1.1, alias="AE_AFFILIATE_MIN_INTERVAL")

    # --- Scraper for search pages (no key, no browser). ---
    scrape_enabled: bool = Field(True, alias="SCRAPE_ENABLED")
    scrape_min_interval: float = Field(2.0, alias="SCRAPE_MIN_INTERVAL")
    scrape_impersonate: str = Field("chrome", alias="SCRAPE_IMPERSONATE")

    # --- Browser over CDP. Empty disables it. ---
    browser_cdp_url: str = Field("", alias="BROWSER_CDP_URL")
    browser_timeout: float = Field(45.0, alias="BROWSER_TIMEOUT")
    browser_min_interval: float = Field(3.0, alias="BROWSER_MIN_INTERVAL")

    # --- Order in which backends are tried. ---
    search_backends: Annotated[list[str], NoDecode] = Field(["affiliate", "scrape"], alias="SEARCH_BACKENDS")
    product_backends: Annotated[list[str], NoDecode] = Field(
        ["affiliate", "browser"], alias="PRODUCT_BACKENDS"
    )

    # --- Cache. ---
    cache_path: str = Field("/data/cache.sqlite3", alias="CACHE_PATH")
    cache_ttl_search: int = Field(3600, alias="CACHE_TTL_SEARCH")
    cache_ttl_product: int = Field(3600, alias="CACHE_TTL_PRODUCT")

    # --- Pause on a backend after AliExpress shows an anti-bot block. ---
    block_cooldown: int = Field(900, alias="BLOCK_COOLDOWN")

    host: str = Field("0.0.0.0", alias="HOST")
    port: int = Field(8000, alias="PORT")
    log_level: str = Field("INFO", alias="LOG_LEVEL")

    @field_validator("search_backends", "product_backends", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip().lower() for part in value.split(",") if part.strip()]
        return value

    @field_validator("currency", "country", "language")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()

    @property
    def affiliate_enabled(self) -> bool:
        return bool(self.affiliate_app_key and self.affiliate_app_secret and self.affiliate_tracking_id)

    @property
    def browser_enabled(self) -> bool:
        return bool(self.browser_cdp_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
