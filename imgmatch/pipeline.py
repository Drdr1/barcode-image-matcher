"""The run loop: free sources first, paid search only when needed."""
from __future__ import annotations

import asyncio
import csv
import json
import os
from collections import Counter, defaultdict

import httpx

from .catalog import Product
from .images import BadImage, inspect, to_webp
from .match import Config, score
from .providers import BudgetExhausted, Provider, ProviderError
from .state import State


class RateLimiter:
    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second if per_second else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = asyncio.get_running_loop().time()
            wait = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.interval
        if wait:
            await asyncio.sleep(wait)


class Pipeline:
    def __init__(self, state: State, client: httpx.AsyncClient, providers: list[Provider],
                 out_dir: str, cfg: Config | None = None, *, concurrency: int = 16,
                 max_paid_calls: int | None = None, verifier=None, base_delay: float = 0.5,
                 rate_scale: float = 1.0, max_attempts: int = 3):
        self.state, self.client, self.providers = state, client, providers
        self.out_dir, self.cfg = out_dir, cfg or Config()
        self.concurrency, self.max_paid_calls = concurrency, max_paid_calls
        self.verifier, self.base_delay, self.max_attempts = verifier, base_delay, max_attempts
        self._limiters = {p.name: RateLimiter(p.rate * rate_scale) for p in providers}
        self._in_flight = 0
        self.budget_hit = False
        for sub in ("images", "uncertain"):
            os.makedirs(os.path.join(out_dir, sub), exist_ok=True)

    # --- used by providers -------------------------------------------------
    def limiter(self, provider: Provider) -> RateLimiter:
        return self._limiters[provider.name]

    def reserve_paid_call(self) -> None:
        if self.max_paid_calls is not None and \
                self.state.counter("paid_calls") + self._in_flight >= self.max_paid_calls:
            raise BudgetExhausted()
        self._in_flight += 1

    def release_paid_call(self) -> None:
        self._in_flight -= 1

    # --- one product -------------------------------------------------------
    async def _download(self, url: str) -> bytes:
        for attempt in range(2):
            try:
                r = await self.client.get(url, follow_redirects=True)
                if r.status_code == 200 and len(r.content) <= 8_000_000:
                    return r.content
                raise BadImage("download_failed")
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt:
                    raise BadImage("download_failed") from None
                await asyncio.sleep(self.base_delay)
        raise BadImage("download_failed")

    def _save(self, folder: str, barcode: str, im) -> str:
        rel = os.path.join(folder, f"{barcode}.webp")
        tmp = os.path.join(self.out_dir, rel + ".part")
        with open(tmp, "wb") as fh:
            fh.write(to_webp(im, self.cfg))
        os.replace(tmp, os.path.join(self.out_dir, rel))  # never leaves half a file
        return rel

    async def process(self, product: Product) -> tuple[str, dict]:
        rejected: Counter = Counter()
        best = None
        downloads = 0
        for provider in self.providers:
            candidates = await provider.search(product, self)
            decisions = sorted((score(product, c, self.cfg) for c in candidates),
                               key=lambda d: -d.score)
            for d in decisions:
                if d.status == "reject":
                    rejected[d.reasons[0]] += 1
                    continue
                if downloads >= self.cfg.max_downloads:
                    break
                downloads += 1
                try:
                    im, info = inspect(await self._download(d.candidate.image_url), self.cfg)
                except BadImage as bad:
                    rejected[str(bad)] += 1
                    continue
                if d.status == "uncertain" and self.verifier:
                    verdict = await self.verifier.verify(product, d.candidate, im)
                    self.state.incr("verifier_calls")
                    if verdict == "no":
                        rejected["verifier_said_no"] += 1
                        continue
                    if verdict == "yes":
                        d.status = "match"
                        d.reasons.append("verifier_confirmed")
                if d.status == "match":
                    return "matched", self._record(product, d, info, self._save("images", product.barcode, im), rejected)
                if best is None or d.score > best[0].score:
                    best = (d, info, im)
        if best:
            d, info, im = best
            return "uncertain", self._record(product, d, info, self._save("uncertain", product.barcode, im), rejected)
        return "unmatched", {"barcode": product.barcode, "name": product.name,
                             "quantity": product.qty.label if product.qty else None,
                             "rejected": dict(rejected)}

    @staticmethod
    def _record(product, d, info, path, rejected) -> dict:
        c = d.candidate
        return {"barcode": product.barcode, "name": product.name,
                "quantity": product.qty.label if product.qty else None,
                "file": path, "source": c.provider, "source_title": c.title,
                "source_page": c.page_url, "image_url": c.image_url, "score": round(d.score, 3),
                "reasons": d.reasons, "rejected": dict(rejected), **info}

    # --- the whole run -----------------------------------------------------
    async def run(self, products: list[Product]) -> dict:
        self.state.add_products(products)
        pending = self.state.pending()
        queue: asyncio.Queue = asyncio.Queue()
        for p in products:
            if p.barcode in pending:
                queue.put_nowait(p)

        async def worker():
            while not self.budget_hit:
                try:
                    product = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    status, result = await self.process(product)
                except BudgetExhausted:
                    self.budget_hit = True   # stays pending for the next run
                    return
                except ProviderError as exc:
                    if self.state.bump_attempts(product.barcode) >= self.max_attempts:
                        self.state.set_result(product.barcode, "error",
                                              {"barcode": product.barcode, "error": str(exc)})
                    continue                 # otherwise stays pending
                self.state.set_result(product.barcode, status, result)

        tasks = [asyncio.create_task(worker()) for _ in range(self.concurrency)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return self.summary()

    # --- after the run -----------------------------------------------------
    def flag_shared_images(self) -> int:
        """The same picture on several barcodes is a placeholder or a family
        photo, not a product photo: move those from matched to uncertain."""
        groups = defaultdict(list)
        for barcode, _, result in self.state.results("matched"):
            groups[result["dhash"]].append((barcode, result))
        moved = 0
        for items in groups.values():
            if len(items) < self.cfg.shared_image_limit:
                continue
            for barcode, result in items:
                new = os.path.join("uncertain", f"{barcode}.webp")
                os.replace(os.path.join(self.out_dir, result["file"]), os.path.join(self.out_dir, new))
                result["file"] = new
                result["reasons"] = result["reasons"] + ["image_shared_by_other_barcodes"]
                self.state.set_result(barcode, "uncertain", result)
                moved += 1
        return moved

    def summary(self) -> dict:
        counts = self.state.counts()
        out = {"products": sum(counts.values()), **{k: counts.get(k, 0) for k in
               ("matched", "uncertain", "unmatched", "pending", "error")},
               "paid_calls": self.state.counter("paid_calls"),
               "verifier_calls": self.state.counter("verifier_calls"),
               "budget_reached": self.budget_hit}
        for p in self.providers:
            out[f"{p.name}_calls"] = self.state.counter(f"calls:{p.name}")
            out[f"{p.name}_cache_hits"] = self.state.counter(f"cache_hits:{p.name}")
        return out

    def export(self) -> dict:
        self.flag_shared_images()
        summary = self.summary()
        fields = ["barcode", "name", "quantity", "file", "source", "source_page", "image_url",
                  "width", "height", "score", "reasons", "rejected", "error"]
        with open(os.path.join(self.out_dir, "metadata.jsonl"), "w", encoding="utf-8") as meta:
            for status in ("matched", "uncertain", "unmatched", "error"):
                with open(os.path.join(self.out_dir, f"{status}.csv"), "w", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
                    w.writeheader()
                    for _, _, result in self.state.results(status):
                        meta.write(json.dumps({"status": status, **result}, ensure_ascii=False) + "\n")
                        row = dict(result)
                        for k in ("reasons", "rejected"):
                            if k in row:
                                row[k] = json.dumps(row[k], ensure_ascii=False)
                        w.writerow(row)
        with open(os.path.join(self.out_dir, "summary.json"), "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
        return summary
