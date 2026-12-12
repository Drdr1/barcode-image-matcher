"""A synthetic world with a known answer for every barcode.

It builds a Serbian-style catalog (41 stores, mixed Latin and Cyrillic, sizes
written several ways), a fake barcode database and a fake image search, and
plants the traps a real run meets: wrong pack sizes, multipacks, other
variants, stock-photo sites, tiny and broken images, shared "no image"
placeholders, rate limits, server errors and a crash in the middle.

Nothing here talks to the internet. The numbers it prints are measured
against the planted answer key, so they show that the method works, not what
accuracy a real catalog will reach.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import random
import shutil
import sys
import zlib

import httpx
from PIL import Image, ImageDraw

from .catalog import load_catalog
from .match import Config
from .pipeline import Pipeline
from .providers import OpenFoodFacts, SerperImages
from .state import State

BRANDS = ["Dolina", "Zlatno Polje", "Morava", "Planinka", "Bela Rada", "Stari Mlin",
          "Vrelo", "Košnica", "Ravnica", "Šumadinka", "Đerdap", "Čarda"]
FAMILIES = [  # name, variants, sizes
    ("jogurt", ["2,8%", "1%", "voćni jagoda", "voćni breskva"], ["180g", "500g", "1kg", "1,5kg"]),
    ("mleko", ["2,8%", "3,2%", "1%"], ["0,5l", "1l", "1,5l"]),
    ("sok", ["jabuka", "narandža", "višnja", "breskva"], ["0,2l", "1l", "2l"]),
    ("kafa mlevena", ["klasik", "premium"], ["100g", "200g", "500g"]),
    ("čokolada", ["mlečna", "crna", "lešnik"], ["80g", "100g", "250g"]),
    ("pivo", ["svetlo", "tamno"], ["0,33l", "0,5l", "6x0,33l"]),
    ("deterdžent", ["color", "white"], ["1kg", "3kg", "5kg"]),
    ("testenina", ["špagete", "fusili", "makarone"], ["400g", "500g", "1kg"]),
    ("brašno", ["tip 400", "tip 500"], ["1kg", "2kg", "5kg"]),
    ("voda", ["negazirana", "gazirana"], ["0,5l", "1,5l", "6x1,5l"]),
]
SHOPS = ["maxi-shop.test", "idea-online.test", "univer.test", "lilly.test", "dis.test", "cenoteka.test"]
STOCK = ["shutterstock.com", "alamy.com", "dreamstime.com"]
SIZE_STYLES = {"500g": ["500g", "500 g", "0,5kg", "500 gr"], "1kg": ["1kg", "1 kg", "1000g"],
               "1l": ["1l", "1 L", "1000ml"], "0,5l": ["0,5l", "500ml", "0.5 L"],
               "1,5l": ["1,5l", "1.5L", "1500 ml"], "0,33l": ["0,33l", "330ml", "0.33 l"]}
_LAT2CYR = {"lj": "љ", "nj": "њ", "dž": "џ", "a": "а", "b": "б", "v": "в", "g": "г", "d": "д",
            "đ": "ђ", "e": "е", "ž": "ж", "z": "з", "i": "и", "j": "ј", "k": "к", "l": "л",
            "m": "м", "n": "н", "o": "о", "p": "п", "r": "р", "s": "с", "t": "т", "ć": "ћ",
            "u": "у", "f": "ф", "h": "х", "c": "ц", "č": "ч", "š": "ш"}


def to_cyrillic(s: str) -> str:
    out, i, low = [], 0, s.lower()
    while i < len(s):
        two = low[i:i + 2]
        if two in _LAT2CYR:
            out.append(_LAT2CYR[two]); i += 2
        elif low[i] in _LAT2CYR:
            out.append(_LAT2CYR[low[i]]); i += 1
        else:
            out.append(s[i]); i += 1
    return "".join(out)


def ean13(n: int) -> str:
    body = f"860{n:09d}"
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body[::-1]))
    return body + str((10 - total % 10) % 10)


def style(size: str, rng: random.Random) -> str:
    return rng.choice(SIZE_STYLES.get(size, [size]))


def picture(key: str, side: int = 600) -> bytes:
    """A distinct picture per key, so equal keys give equal image hashes."""
    rng = random.Random(zlib.crc32(key.encode()))
    im = Image.new("RGB", (side, side), tuple(rng.randrange(120, 256) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(14):
        x0, y0 = rng.randrange(side), rng.randrange(side)
        d.rectangle([x0, y0, x0 + rng.randrange(20, side // 2), y0 + rng.randrange(20, side // 2)],
                    fill=tuple(rng.randrange(256) for _ in range(3)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return out.getvalue()


class World:
    """Catalog, fake sources and the answer key."""

    def __init__(self, n_products: int = 600, seed: int = 7):
        rng = random.Random(seed)
        combos = [(b, f, v, s) for b in BRANDS for f, vs, ss in FAMILIES for v in vs for s in ss]
        rng.shuffle(combos)
        self.items = []
        for i, (brand, fam, variant, size) in enumerate(combos[:n_products]):
            self.items.append({"barcode": ean13(i + 1), "brand": brand, "family": fam,
                               "variant": variant, "size": size})
        self.by_code = {it["barcode"]: it for it in self.items}
        self.sizes = {f: ss for f, _, ss in FAMILIES}
        self.variants = {f: vs for f, vs, _ in FAMILIES}
        self.truth: dict[str, str | None] = {}    # image url -> barcode it really shows
        self.usable: set[str] = set()             # barcodes with a good correct image somewhere
        self.off: dict[str, dict] = {}
        self.serper: dict[str, list[dict]] = {}
        self.stats = {"serper_requests": 0, "serper_ok": {}, "off_requests": 0,
                      "image_requests": 0, "injected_429": 0, "injected_503": 0, "injected_timeouts": 0}
        self.crash_at_serper_call: int | None = None
        for it in self.items:
            self._plant(it, rng)

    def title(self, it, size=None, variant=None, rng=None) -> str:
        size = it["size"] if size is None else size
        if rng and size:
            size = style(size, rng)
        variant = it["variant"] if variant is None else variant
        return " ".join(x for x in (it["brand"], it["family"], variant, size) if x)

    def _img(self, kind: str, shows: str | None, key: str) -> str:
        url = f"http://img.test/{kind}/{key}.jpg"
        self.truth[url] = shows if kind in ("ok", "sibling") else None
        return url

    def _plant(self, it, rng):
        code = it["barcode"]
        other_sizes = [s for s in self.sizes[it["family"]] if s != it["size"]]
        other_variants = [v for v in self.variants[it["family"]] if v != it["variant"]]
        roll = rng.random()
        if roll < 0.35:      # barcode database has it, correctly
            self.off[code] = {"product_name": f'{it["family"]} {it["variant"]}', "brands": it["brand"],
                              "quantity": style(it["size"], rng), "image_front_url": self._img("ok", code, code)}
            self.usable.add(code)
        elif roll < 0.41:    # barcode database has the wrong pack photographed
            wrong = rng.choice(other_sizes)
            self.off[code] = {"product_name": f'{it["family"]} {it["variant"]}', "brands": it["brand"],
                              "quantity": wrong, "image_front_url": self._img("sibling", None, f"{code}-off")}
        cands = []

        def add(title, url, w=800, h=800, shop=None, link_code=False):
            shop = shop or rng.choice(SHOPS)
            link = f"https://{shop}/p/{code if link_code else rng.randrange(10**6)}"
            cands.append({"title": f"{title} | {shop.split('.')[0]}", "imageUrl": url, "imageWidth": w,
                          "imageHeight": h, "domain": shop, "link": link})

        if rng.random() < 0.72:   # a correct result exists
            add(self.title(it, rng=rng), self._img("ok", code, code), link_code=rng.random() < 0.4)
            self.usable.add(code)
        if rng.random() < 0.5:
            add(self.title(it, size=rng.choice(other_sizes), rng=rng), self._img("sibling", None, f"{code}-size"))
        if rng.random() < 0.2 and "x" not in it["size"]:
            add(self.title(it, size=f'6x{it["size"]}'), self._img("sibling", None, f"{code}-multi"))
        if rng.random() < 0.1 and "x" not in it["size"]:
            add(self.title(it, rng=rng) + " multipack", self._img("sibling", None, f"{code}-multi2"))
        if rng.random() < 0.25:
            add(self.title(it, variant=rng.choice(other_variants), rng=rng), self._img("sibling", None, f"{code}-var"))
        if rng.random() < 0.15:
            add(self.title(it, rng=rng), self._img("stock", None, code), shop=rng.choice(STOCK))
        if rng.random() < 0.15:
            add(self.title(it, rng=rng), self._img("small", None, code), w=150, h=150)
        if rng.random() < 0.06:   # search metadata claims a big image, the file is tiny
            add(self.title(it, rng=rng), self._img("small", None, f"{code}-lie"))
        if rng.random() < 0.05:
            add(self.title(it, rng=rng), self._img("broken", None, code))
        if rng.random() < 0.15:   # right picture, title without the size
            add(self.title(it, size=""), self._img("ok", code, code))
        if rng.random() < 0.10:   # wrong picture, title without the size
            add(self.title(it, size=""), self._img("sibling", None, f"{code}-nosize"))
        if rng.random() < 0.05:   # shop serves its "no image" placeholder
            add(self.title(it, rng=rng), "http://img.test/placeholder/none.jpg")
            self.truth["http://img.test/placeholder/none.jpg"] = None
        rng.shuffle(cands)
        for i, c in enumerate(cands):
            c["position"] = i + 1
        self.serper[code] = cands

    # --- catalog -----------------------------------------------------------
    def write_catalog(self, path: str, seed: int = 11) -> None:
        rng = random.Random(seed)
        stores = [f"store-{i:02d}" for i in range(1, 42)]
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["barcode", "name", "quantity", "price", "store"])
            for it in self.items:
                for store in rng.sample(stores, rng.randint(1, 8)):
                    size = style(it["size"], rng)
                    if rng.random() < 0.5:
                        name, qty = self.title(it, size=""), size
                    else:
                        name, qty = self.title(it, size=size), ""
                    form = rng.random()
                    if form < 0.2:
                        name = name.upper()
                    elif form < 0.4:
                        name = to_cyrillic(name)
                    w.writerow([it["barcode"], name, qty, f"{rng.uniform(40, 900):.2f}", store])
            w.writerow(["8600000000000", "neispravan barkod", "1kg", "10.00", "store-01"])  # bad check digit

    # --- fake HTTP ---------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "off.test":
            self.stats["off_requests"] += 1
            code = path.split("/")[-1].removesuffix(".json")
            if code in self.off:
                return httpx.Response(200, json={"status": 1, "code": code, "product": self.off[code]})
            return httpx.Response(404, json={"status": 0})
        if host == "serper.test":
            assert request.headers.get("x-api-key"), "API key header missing"
            self.stats["serper_requests"] += 1
            n = self.stats["serper_requests"]
            if self.crash_at_serper_call and n == self.crash_at_serper_call:
                self.crash_at_serper_call = None
                raise SimulatedCrash("power cut")
            if n % 17 == 0:
                self.stats["injected_429"] += 1
                return httpx.Response(429, headers={"retry-after": "0"})
            if n % 29 == 0:
                self.stats["injected_503"] += 1
                return httpx.Response(503)
            q = json.loads(request.content)["q"]
            self.stats["serper_ok"][q] = self.stats["serper_ok"].get(q, 0) + 1
            return httpx.Response(200, json={"images": self.serper.get(q.split()[0], [])})
        if host == "img.test":
            self.stats["image_requests"] += 1
            if self.stats["image_requests"] % 41 == 0:
                self.stats["injected_timeouts"] += 1
                raise httpx.ReadTimeout("slow image host", request=request)
            kind, key = path.strip("/").split("/")
            if kind == "broken":
                return httpx.Response(200, content=picture(key)[:900])
            if kind == "small":
                return httpx.Response(200, content=picture(key, 150))
            if kind == "placeholder":
                return httpx.Response(200, content=picture("no-image-placeholder"))
            return httpx.Response(200, content=picture(f"{kind}/{key}"))
        return httpx.Response(404)


class SimulatedCrash(RuntimeError):
    pass


def evaluate(world: World, state: State) -> dict:
    matched = correct = 0
    wrong = []
    for barcode, _, result in state.results("matched"):
        matched += 1
        if world.truth.get(result["image_url"]) == barcode:
            correct += 1
        else:
            wrong.append({"barcode": barcode, "title": result["source_title"], "reasons": result["reasons"]})
    uncertain_right = sum(world.truth.get(r["image_url"]) == b for b, _, r in state.results("uncertain"))
    found = {b for b, _, _ in state.results("matched")} & world.usable
    return {"matched": matched, "matched_correct": correct,
            "accuracy_on_matched": round(correct / matched, 4) if matched else None,
            "products_with_a_good_image_available": len(world.usable),
            "of_those_matched": len(found),
            "uncertain_that_were_actually_right": uncertain_right, "wrong_matches": wrong}


async def run_once(world: World, catalog: str, out: str, **kw) -> tuple[dict, Pipeline]:
    products, _ = load_catalog(catalog)
    state = State(os.path.join(out, "state.sqlite"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler), timeout=10) as client:
        pipe = Pipeline(state, client,
                        [OpenFoodFacts("http://off.test"), SerperImages("http://serper.test", api_key="demo-key")],
                        out, Config(), base_delay=0.001, rate_scale=1000, **kw)
        try:
            summary = await pipe.run(products)
        finally:
            await asyncio.sleep(0)
    return summary, pipe


def main(out: str = "demo_out", n: int = 600) -> dict:
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    world = World(n)
    catalog = os.path.join(out, "catalog.csv")
    world.write_catalog(catalog)
    _, cat_stats = load_catalog(catalog)

    world.crash_at_serper_call = 150
    try:
        asyncio.run(run_once(world, catalog, out))
        raise SystemExit("the planted crash did not happen")
    except SimulatedCrash:
        state = State(os.path.join(out, "state.sqlite"))
        after_crash = state.counts()
        state.close()

    summary, pipe = asyncio.run(run_once(world, catalog, out))
    summary = pipe.export()
    report = {"catalog": cat_stats, "after_crash": after_crash, "final": summary,
              "answer_key": evaluate(world, pipe.state),
              "paid_searches_sent_twice": sum(1 for v in world.stats["serper_ok"].values() if v > 1),
              "faults_injected": {k: v for k, v in world.stats.items() if k.startswith("injected")}}
    with open(os.path.join(out, "demo_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
    return report


if __name__ == "__main__":
    rep = main(*sys.argv[1:2])
    print(json.dumps(rep, indent=2, ensure_ascii=False))
