# Design: AliExpress API

Date: 2026-12-21

## Intent

One Docker service that several clients share for AliExpress lookups:

- A research agent searches for products and reads full detail, including the seller's description.
- A price tracker (PriceBuddy) reads the current price of a product. PriceBuddy keeps the price history.

The owner preferred no API key and no browser, and accepted a compromise if it was the correct solution.

## Constraints found (21 Dec 2026)

- Search pages embed their product list as JSON. A plain HTTP client gets it.
- Product pages ship empty. They load data from a signed internal endpoint. The anti-bot system
  refuses plain HTTP calls to it, so product detail needs either the official API or a real browser.
- The official Affiliate API returns no description, no specs and no per-variant prices.
- The description page URL (in the product data) is signed, and a plain HTTP request can fetch it.
- PriceBuddy's "Custom fetch API" scraper expects HTML, then applies its own extraction strategies.

## Approaches considered

1. **Use an existing project as is.** No single project covered REST, MCP, search, price and
   description. justinritchie/aliexpress-mcp-server uses personal cookies and stdio only.
   jnslmk/aliexpress-mcp has MCP only. Itstommy10/aliexpress-price-proxy has no search.
2. **Run jnslmk and Itstommy10 side by side.** Two containers, two response shapes.
3. **One service with backends that the service tries in order (chosen).** The Affiliate API for
   stable prices, a key-less scraper for search, and an optional browser for full detail and descriptions.

## Decisions

- Owner: description is for research agents only. The browser path, which is slower, is acceptable for it.
- Owner: REST and MCP on the same port.
- Builder's call: Python, FastAPI, FastMCP. curl_cffi for search. Playwright over CDP to a separate
  browserless container, so the API image does not ship a browser.
- Builder's call: no price history in this service. PriceBuddy stores history.
- Builder's call: SQLite cache, 1 hour by default. Pacing for each backend, and a 15-minute pause after a block.
- Builder's call: `/pricebuddy` returns HTML with Schema.org JSON-LD, because PriceBuddy expects HTML.
- Owner: users run it from `docker-compose.yml` alone, with the published image `jez500/aliexpress-api`.
  All settings are inline in that file, with defaults. Only `BROWSER_TOKEN` must go in `.env`.
- Owner: a push to `main` publishes `latest`. A `v*` tag publishes its version (`1.2.3`, `1.2`).

## Left open

- The Dropshipping API (`aliexpress.ds.product.get`) may return descriptions and variants without a
  browser. It needs a different app type and, probably, an OAuth login. Not verified.
- The browser backend was tested on a few products from one home IP. Its long-run block rate is unknown.
