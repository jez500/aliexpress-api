"""Product IDs and URLs."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .errors import InvalidInput

_BARE_ID = re.compile(r"^\d{6,20}$")
_URL_ID = re.compile(r"/item/(?:[^/]*/)?(\d{6,20})(?:\.html)?")
_ALIEXPRESS_HOST = re.compile(r"(^|\.)aliexpress\.(com|us|ru)$|(^|\.)aliexpress-media\.com$")


def product_id(value: str) -> str:
    """Return the numeric product ID of a bare ID or an AliExpress product URL."""
    value = (value or "").strip()
    if _BARE_ID.match(value):
        return value

    parts = urlsplit(value if "://" in value else f"https://{value}")
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not _ALIEXPRESS_HOST.search(host):
        raise InvalidInput(f"not an AliExpress product URL or ID: {value!r}")

    match = _URL_ID.search(parts.path)
    if not match:
        raise InvalidInput(f"no product ID in URL: {value!r}")
    return match.group(1)


def product_url(pid: str) -> str:
    return f"https://www.aliexpress.com/item/{pid}.html"


def absolute_url(raw: str | None) -> str | None:
    """Turn a protocol-relative CDN URL (//ae-pic...) into https."""
    if not raw:
        return None
    return f"https:{raw}" if raw.startswith("//") else raw
