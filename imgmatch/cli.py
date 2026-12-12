"""Command line: imgmatch run | imgmatch demo"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random

import httpx

from .catalog import load_catalog
from .match import Config
from .pipeline import Pipeline
from .providers import OpenFoodFacts, SerperImages
from .state import State


async def _run(args) -> dict:
    products, stats = load_catalog(args.catalog)
    print("catalog:", json.dumps(stats))
    if args.sample:
        products = random.Random(args.seed).sample(products, min(args.sample, len(products)))
    providers = [OpenFoodFacts()]
    if not args.free_only:
        if not os.environ.get("SERPER_API_KEY"):
            raise SystemExit("Set SERPER_API_KEY in the environment, or pass --free-only.")
        providers.append(SerperImages())
    os.makedirs(args.out, exist_ok=True)
    state = State(os.path.join(args.out, "state.sqlite"))
    headers = {"User-Agent": "imgmatch/0.1 (product image matching)"}
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        pipe = Pipeline(state, client, providers, args.out, Config(),
                        concurrency=args.concurrency, max_paid_calls=args.max_paid_calls)
        await pipe.run(products)
        return pipe.export()


def main() -> None:
    ap = argparse.ArgumentParser(prog="imgmatch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="match images for a catalog; safe to stop and start again")
    run.add_argument("--catalog", required=True, help="CSV with barcode,name,quantity,price,store")
    run.add_argument("--out", default="out")
    run.add_argument("--sample", type=int, help="work on a random sample of this many barcodes")
    run.add_argument("--seed", type=int, default=1)
    run.add_argument("--concurrency", type=int, default=16)
    run.add_argument("--max-paid-calls", type=int, help="stop cleanly after this many paid searches")
    run.add_argument("--free-only", action="store_true", help="use only the free barcode database")
    demo = sub.add_parser("demo", help="run against the built-in synthetic world")
    demo.add_argument("--out", default="demo_out")
    args = ap.parse_args()
    if args.cmd == "demo":
        from .demo import main as demo_main
        print(json.dumps(demo_main(args.out), indent=2, ensure_ascii=False))
    else:
        print(json.dumps(asyncio.run(_run(args)), indent=2))


if __name__ == "__main__":
    main()
