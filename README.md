# AliExpress API

A self-hosted service for AliExpress search and product lookups. It returns structured JSON.
Several services can share one instance:

- **Agents** connect over MCP (streamable HTTP) at `/mcp/`.
- **Price trackers** such as PriceBuddy call `/pricebuddy?url=…`, which returns HTML with Schema.org data.
- **Anything else** calls the REST endpoints. OpenAPI docs are at `/docs`.

## How it gets data

The service has three backends. It tries them in order until one answers.

| Backend | Needs | Search | Product detail | Description | Notes |
|---|---|---|---|---|---|
| `affiliate` | Affiliate API key | yes | yes | no | Official and stable. Knows only products in the affiliate program. One price per product, no variants. |
| `scrape` | nothing | yes | no | no | Reads the JSON that the search page embeds. Uses a Chrome TLS fingerprint (curl_cffi). |
| `browser` | the browser container | no | yes | yes | Loads the product page in headless Chrome. Gives variants with prices and stock, specs, shipping and the description. About 5–10 s per product. |

Default order:

- Search: `affiliate`, then `scrape`.
- Product: `affiliate`, then `browser`.
- Product with `include=description`: `browser` first, because only the browser can read the description.

Each backend is paced (one call at a time, with a minimum gap). After AliExpress shows an anti-bot
page, the service pauses that backend for `BLOCK_COOLDOWN` seconds (default 900). Results are cached in SQLite.

## Run it

You need only [`docker-compose.yml`](docker-compose.yml). You do not need the rest of the repo.

```sh
mkdir aliexpress-api && cd aliexpress-api
curl -fsSLO https://raw.githubusercontent.com/jez500/aliexpress-api/main/docker-compose.yml
echo "BROWSER_TOKEN=$(openssl rand -hex 24)" > .env
docker compose up -d
curl localhost:8000/health
```

The compose file starts two containers:

- `jez500/aliexpress-api:latest`, the service, on port 8000.
- `ghcr.io/browserless/chromium`, the browser. It publishes no port.

### Settings

Put settings in `.env`, next to `docker-compose.yml`. Every setting has a default, except `BROWSER_TOKEN`.
See [`.env.example`](.env.example) for the full list. The ones you will most likely change:

| Setting | Default | Meaning |
|---|---|---|
| `BROWSER_TOKEN` | (required) | Shared secret between the service and the browser container. |
| `AE_CURRENCY` / `AE_COUNTRY` / `AE_LANGUAGE` | `USD` / `US` / `EN` | Default market. Each request can override it. |
| `API_KEY` | empty | Key that clients must send. Empty allows every caller that can reach the port. |
| `AE_APP_KEY` / `AE_APP_SECRET` / `AE_TRACKING_ID` | empty | Affiliate API credentials (optional). |
| `PORT` | `8000` | Host port. |

After you change `.env`, run `docker compose up -d` again.

### Image tags

| Tag | Built from |
|---|---|
| `latest` | The newest commit on `main`. |
| `1.0.0`, `1.0` | A release tag (`v1.0.0`). Use one of these to stay on a release. |
| `main-<sha>` | One commit on `main`. |

To pin a release, change `image: jez500/aliexpress-api:latest` to, for example, `jez500/aliexpress-api:1.0`.

### Without the browser

The browser is optional. Without it, the service still does search, and product detail through the
Affiliate API. To run without it, remove the `browser` service, the `depends_on` lines and the
`BROWSER_CDP_URL` line from `docker-compose.yml`. Then `BROWSER_TOKEN` is not needed.

### Get an Affiliate API key (optional, recommended for price tracking)

1. Create a developer account at <https://openservice.aliexpress.com>. Pick the **Affiliate** developer
   type, then create an app in the Affiliate category. AliExpress reviews it by hand.
2. Sign up at <https://portals.aliexpress.com> and create a **tracking ID**.
3. Put `AE_APP_KEY`, `AE_APP_SECRET` and `AE_TRACKING_ID` in `.env`, then run `docker compose up -d`.

## REST API

All endpoints take optional `currency`, `country` and `language` parameters. The defaults come from
`AE_CURRENCY`, `AE_COUNTRY` and `AE_LANGUAGE`. Add `source=affiliate|scrape|browser` to use one backend only.

```sh
# Search. sort: relevance | orders | price_asc | price_desc | newest
curl 'localhost:8000/search?q=usb+c+cable&page_size=10&sort=orders&max_price=20'

# Product detail, by ID or URL
curl 'localhost:8000/product/1005006505041416'
curl 'localhost:8000/product?url=https://www.aliexpress.com/item/1005006505041416.html'

# With the description (uses the browser)
curl 'localhost:8000/product/1005006505041416?include=description'
```

Every response has a `meta` object: which backend answered, the market, whether the result came from
the cache, and warnings (for example, a backend that failed before another one answered).

Errors are JSON: `{"error": ..., "detail": ..., "attempts": [...]}`.

| Status | Meaning |
|---|---|
| 400 | The input is not an AliExpress product URL or ID. |
| 401 | `API_KEY` is set and the request did not send it. |
| 404 | No backend knows the product. |
| 502 | AliExpress returned an error or data that the service could not read. |
| 503 | AliExpress blocked the request, or no backend is configured for it. |

### Prices

- **Search prices** are the lowest price of any variant.
- **Product prices** are the price of the variant that AliExpress selects by default. This can be a
  new-customer or limited-quantity deal. Each entry in `variants` has its own price.
- **Affiliate API prices** come from AliExpress's affiliate system. They can differ from the prices on the website.

## PriceBuddy

In PriceBuddy, add a scraper service of type **Custom fetch API**:

| Setting | Value |
|---|---|
| Endpoint | `http://<host>:8000/pricebuddy` |
| Method | GET |
| Request format | Query params |
| URL param | `url` |
| Authentication | None, or "Key in a query param" with key param `api_key` (when `API_KEY` is set) |
| Response format | Raw HTML |
| Each request costs money | off |

Then set the AliExpress store to use this scraper service, with the **Schema.org** strategy for price,
title and image. The page also has `#price`, `#title` and `#image` elements for CSS selectors.
The endpoint never uses the description, so it stays on the fast path when the Affiliate API is configured.

## MCP (agents)

The MCP endpoint is `http://<host>:8000/mcp/` (streamable HTTP). It has two tools:

- `search_aliexpress(query, page, page_size, sort, min_price, max_price, currency, country)`
- `get_aliexpress_product(product, include_description=true, currency, country)`

Example client config:

```json
{
  "mcpServers": {
    "aliexpress": {
      "type": "http",
      "url": "http://localhost:8000/mcp/",
      "headers": { "Authorization": "Bearer <API_KEY>" }
    }
  }
}
```

## Development

```sh
uv sync
uv run pytest
uv run ruff check src tests
BROWSER_CDP_URL='ws://localhost:3000?token=…&stealth=true' CACHE_PATH=./cache.sqlite3 uv run aliexpress-api
```

The tests use saved copies of real AliExpress responses (`tests/fixtures`). They do not call AliExpress.

To run the stack from source instead of the published image:

```sh
cp .env.example .env
docker compose -f docker-compose.yml -f compose.build.yml up -d --build
```

### CI and releases

- `.github/workflows/tests.yml` runs lint and tests, then builds the image and checks that it answers
  `/health`. It runs on pushes to `main` and on pull requests.
- `.github/workflows/docker.yml` runs on pushes to `main` and on `v*` tags. It runs the tests, then
  pushes a multi-arch image (amd64, arm64) to Docker Hub as `jez500/aliexpress-api`:
  - A push to `main` publishes `latest` and `main-<sha>`.
  - Tag `v1.2.3` publishes `1.2.3` and `1.2`. Only `main` moves `latest`.
- The publish job needs the repository secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`.

## Limits

- The `scrape` and `browser` backends read undocumented AliExpress pages. AliExpress can change them at any time.
- AliExpress's anti-bot system blocks some requests. A burst of requests can block an IP for an hour or more.
  Keep the pacing settings, and use the cache.
- In testing, the browser backend was blocked when browserless ran without `stealth=true`.
  `docker-compose.yml` sets it.
- The browserless image uses the SSPL licence. Self-hosting it for your own use is allowed. Read its licence before you offer it as a service to others.
