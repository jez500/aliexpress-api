"""A minimal HTML product page for price trackers such as PriceBuddy.

PriceBuddy's "Custom fetch API" scraper expects HTML. It then reads the price with
its own strategies, for example Schema.org JSON-LD, CSS selectors or regex.
This page carries the same data in JSON-LD, Open Graph tags and plain elements.
"""

from __future__ import annotations

import json
from html import escape

from .models import Product


def render(product: Product) -> str:
    price = f"{product.price:.2f}" if product.price is not None else ""
    availability = "https://schema.org/InStock" if product.available else "https://schema.org/OutOfStock"
    offer: dict = {
        "@type": "Offer",
        "url": product.url,
        "priceCurrency": product.currency,
        "availability": availability,
    }
    if price:
        offer["price"] = price
    data: dict = {
        "@context": "https://schema.org",
        "@type": "Product",
        "productID": product.id,
        "sku": product.id,
        "name": product.title,
        "url": product.url,
        "offers": offer,
    }
    if product.image:
        data["image"] = product.image
    if product.shop and product.shop.name:
        data["brand"] = {"@type": "Brand", "name": product.shop.name}
    if product.rating is not None and product.review_count:
        data["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": product.rating,
            "reviewCount": product.review_count,
        }
    # Escape "</" so that a title cannot close the script element.
    json_ld = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")

    title = escape(product.title or product.id)
    image = escape(product.image or "")
    currency = escape(product.currency or "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<link rel="canonical" href="{escape(product.url)}">
<meta property="og:type" content="product">
<meta property="og:title" content="{title}">
<meta property="og:url" content="{escape(product.url)}">
<meta property="og:image" content="{image}">
<meta property="product:price:amount" content="{price}">
<meta property="product:price:currency" content="{currency}">
<script type="application/ld+json">{json_ld}</script>
</head>
<body>
<h1 id="title">{title}</h1>
<img id="image" src="{image}" alt="">
<p><span id="price">{price}</span> <span id="currency">{currency}</span></p>
<p id="availability">{"in stock" if product.available else "out of stock"}</p>
</body>
</html>
"""
