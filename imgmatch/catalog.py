"""Load a store catalog and reduce it to one record per barcode."""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass

from .text import Quantity, fold, parse_quantity, to_latin


@dataclass
class Product:
    barcode: str
    name: str
    qty: Quantity | None
    rows: int = 1
    stores: int = 1


def valid_ean(code: str) -> bool:
    """EAN-8 / EAN-13 check digit."""
    if not code.isdigit() or len(code) not in (8, 13):
        return False
    digits = [int(c) for c in code]
    body, check = digits[:-1], digits[-1]
    # weights alternate 3,1 starting from the digit next to the check digit
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(body[::-1]))
    return (10 - total % 10) % 10 == check


def load_catalog(path: str) -> tuple[list[Product], dict]:
    """Read barcode,name,quantity,price,store rows; return unique products.

    For each barcode the most common spelling of the name wins, and the pack
    size is the majority size across stores. Barcodes whose stores disagree on
    the size are counted so they can be reviewed.
    """
    names: dict[str, Counter] = defaultdict(Counter)
    shown: dict[str, dict[str, str]] = defaultdict(dict)
    sizes: dict[str, Counter] = defaultdict(Counter)
    stores: dict[str, set] = defaultdict(set)
    rows = invalid = 0
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows += 1
            code = (row.get("barcode") or "").strip()
            if not valid_ean(code):
                invalid += 1
                continue
            name = (row.get("name") or "").strip()
            key = fold(name)
            names[code][key] += 1
            shown[code].setdefault(key, to_latin(name))
            qty = parse_quantity(row.get("quantity") or "") or parse_quantity(name)
            if qty:
                sizes[code][qty] += 1
            stores[code].add(row.get("store") or "")
    products, conflicts = [], 0
    for code in sorted(names):
        key = names[code].most_common(1)[0][0]
        qty = None
        if sizes[code]:
            qty = sizes[code].most_common(1)[0][0]
            if any(not qty.same(other) for other in sizes[code]):
                conflicts += 1
        products.append(Product(code, shown[code][key], qty,
                                rows=sum(names[code].values()), stores=len(stores[code])))
    stats = {"rows": rows, "unique_barcodes": len(products),
             "invalid_barcodes": invalid, "size_conflicts": conflicts}
    return products, stats
