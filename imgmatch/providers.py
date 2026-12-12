"""Image sources, cheapest first.

Each provider returns candidates for one product. Raw responses are cached in
SQLite by request, so no request is ever sent twice, across runs or restarts.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random

import httpx

from .catalog import Product
from .match import Candidate
from .state import MISS

RETRY_STATUS = {429, 500, 502, 503, 504}


class ProviderError(Exception):
    """The source kept failing after all retries."""


class BudgetExhausted(Exception):
    """The paid-call limit for this run has been reached."""


async def request_json(client: httpx.AsyncClient, method: str, url: str, *,
                       retries: int = 5, base_delay: float = 0.5, **kw):
    """One JSON request with retries. 404 means "not found" and returns None."""
    last = "no attempt"
    for attempt in range(retries):
        delay = base_delay * (2 ** attempt) * (0.5 + random.random())
        try:
            r = await client.request(method, url, **kw)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = type(exc).__name__
        else:
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
            if r.status_code not in RETRY_STATUS:
                raise ProviderError(f"{url}: HTTP {r.status_code}")
            last = f"HTTP {r.status_code}"
            after = r.headers.get("retry-after", "")
            if after.replace(".", "", 1).isdigit():
                delay = float(after)
        if attempt < retries - 1:
            await asyncio.sleep(delay)
    raise ProviderError(f"{url}: {last} after {retries} attempts")


class Provider:
    name = ""
    paid = False
    rate = 5.0  # requests per second

    def request(self, product: Product) -> dict:
        raise NotImplementedError

    def parse(self, product: Product, raw) -> list[Candidate]:
        raise NotImplementedError

    async def fetch(self, product: Product, client: httpx.AsyncClient, base_delay: float):
        req = self.request(product)
        return await request_json(client, base_delay=base_delay, **req)

    def cache_key(self, product: Product) -> str:
        req = self.request(product)
        req.pop("headers", None)  # never let a key reach the cache
        return hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()

    async def search(self, product: Product, ctx) -> list[Candidate]:
        key = self.cache_key(product)
        raw = ctx.state.cache_get(self.name, key)
        if raw is MISS:
            if self.paid:
                ctx.reserve_paid_call()
            try:
                await ctx.limiter(self).wait()
                raw = await self.fetch(product, ctx.client, ctx.base_delay)
            finally:
                if self.paid:
                    ctx.release_paid_call()
            ctx.state.cache_put(self.name, key, raw)
            ctx.state.incr(f"calls:{self.name}")
            if self.paid:
                ctx.state.incr("paid_calls")
        else:
            ctx.state.incr(f"cache_hits:{self.name}")
        return self.parse(product, raw)


class OpenFoodFacts(Provider):
    """Free lookup by barcode. Tried first, so a hit costs nothing."""
    name = "openfoodfacts"
    rate = 5.0

    def __init__(self, base: str = "https://world.openfoodfacts.org"):
        self.base = base.rstrip("/")

    def request(self, product):
        return {"method": "GET", "url": f"{self.base}/api/v2/product/{product.barcode}.json",
                "params": {"fields": "code,product_name,brands,quantity,image_front_url"}}

    def parse(self, product, raw):
        p = (raw or {}).get("product") or {}
        if not raw or raw.get("status") != 1 or not p.get("image_front_url"):
            return []
        title = " ".join(x for x in (p.get("brands"), p.get("product_name")) if x)
        return [Candidate(self.name, title, p["image_front_url"],
                          page_url=f"{self.base}/product/{product.barcode}", domain="openfoodfacts.org",
                          barcode_exact=True, quantity_text=p.get("quantity") or "")]


class SerperImages(Provider):
    """Paid image search (serper.dev). One request per barcode, at most."""
    name = "serper"
    paid = True
    rate = 10.0

    def __init__(self, base: str = "https://google.serper.dev", api_key: str | None = None,
                 gl: str = "rs", hl: str = "sr", num: int = 10):
        self.base, self.gl, self.hl, self.num = base.rstrip("/"), gl, hl, num
        self.api_key = api_key or os.environ.get("SERPER_API_KEY", "")

    def request(self, product):
        size = product.qty.label if product.qty else ""
        q = " ".join(x for x in (product.barcode, product.name, size) if x)
        return {"method": "POST", "url": f"{self.base}/images",
                "json": {"q": q, "gl": self.gl, "hl": self.hl, "num": self.num},
                "headers": {"X-API-KEY": self.api_key}}

    def parse(self, product, raw):
        out = []
        for im in (raw or {}).get("images") or []:
            if not im.get("imageUrl"):
                continue
            out.append(Candidate(self.name, im.get("title") or "", im["imageUrl"],
                                 page_url=im.get("link") or "", domain=im.get("domain") or "",
                                 width=int(im.get("imageWidth") or 0), height=int(im.get("imageHeight") or 0)))
        return out
