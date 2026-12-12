"""Decide whether an image candidate shows the exact product.

Every check here uses only text and numbers the search already returned, so
wrong pack sizes, multipacks, other variants, stock-photo sites and small
images are thrown out before a single image is downloaded.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import Product
from .text import parse_quantities, percents, says_multipack, tokens

STOCK_DOMAINS = ("shutterstock.", "alamy.", "dreamstime.", "istockphoto.", "gettyimages.",
                 "depositphotos.", "123rf.", "freepik.", "pinterest.", "adobe.com")


@dataclass
class Config:
    min_side: int = 400            # pixels, shortest side
    max_aspect: float = 3.0
    min_stddev: float = 6.0        # below this the picture is a blank
    match_overlap: float = 0.8     # share of product words found in the candidate
    match_precision: float = 0.6   # share of candidate words found in the product
    barcode_overlap: float = 0.3
    uncertain_overlap: float = 0.5
    max_downloads: int = 4         # per product
    shared_image_limit: int = 2    # same picture on this many barcodes = placeholder
    webp_max_side: int = 1000
    webp_quality: int = 85


@dataclass
class Candidate:
    provider: str
    title: str
    image_url: str
    page_url: str = ""
    domain: str = ""
    width: int = 0
    height: int = 0
    barcode_exact: bool = False    # the source was looked up by this barcode
    quantity_text: str = ""        # a separate size field, when the source has one


@dataclass
class Decision:
    candidate: Candidate
    status: str                    # "match", "uncertain" or "reject"
    score: float
    reasons: list[str] = field(default_factory=list)


def score(product: Product, cand: Candidate, cfg: Config) -> Decision:
    text = f"{cand.title} {cand.quantity_text}"
    reasons: list[str] = []

    if any(d in cand.domain.lower() for d in STOCK_DOMAINS):
        return Decision(cand, "reject", 0.0, ["watermark_source"])
    if cand.width and cand.height and min(cand.width, cand.height) < cfg.min_side:
        return Decision(cand, "reject", 0.0, ["low_resolution"])

    barcode_hit = cand.barcode_exact or product.barcode in f"{cand.title} {cand.page_url}"

    want = set(tokens(product.name))
    have = set(tokens(cand.title))
    overlap = len(want & have) / len(want) if want else 0.0
    precision = len(want & have) / len(have) if have else 0.0

    if product.qty and product.qty.count == 1 and says_multipack(text):
        return Decision(cand, "reject", overlap, ["multipack"])
    qty_ok = False
    cand_sizes = parse_quantities(text)
    if product.qty and cand_sizes:
        if any(product.qty.same(q) for q in cand_sizes):
            qty_ok = True
        else:
            multi = any(q.count != product.qty.count for q in cand_sizes)
            return Decision(cand, "reject", overlap, ["multipack" if multi else "wrong_pack_size"])

    want_pct, have_pct = percents(product.name), percents(text)
    if want_pct and have_pct and want_pct != have_pct:
        return Decision(cand, "reject", overlap, ["variant_mismatch"])

    # a different number in the name ("tip 400" vs "tip 500") is another variant
    want_nums = {t for t in want if t.isdigit()}
    have_nums = {t for t in have if t.isdigit()}
    number_differs = bool(want_nums and have_nums - want_nums and not want_nums <= have_nums)

    value = 0.45 * barcode_hit + 0.35 * overlap + 0.2 * qty_ok
    if barcode_hit:
        reasons.append("barcode_on_source")
    if qty_ok:
        reasons.append("pack_size_confirmed")

    if barcode_hit and overlap >= cfg.barcode_overlap and (qty_ok or not product.qty or not cand_sizes):
        if qty_ok or not product.qty:
            return Decision(cand, "match", value, reasons)
        return Decision(cand, "uncertain", value, reasons + ["pack_size_not_stated"])
    if qty_ok and not number_differs and overlap >= cfg.match_overlap and precision >= cfg.match_precision:
        return Decision(cand, "match", value, reasons)
    if overlap >= cfg.uncertain_overlap:
        if not qty_ok:
            reasons.append("pack_size_not_stated")
        if number_differs:
            reasons.append("number_in_name_differs")
        elif overlap < cfg.match_overlap or precision < cfg.match_precision:
            reasons.append("name_only_partly_matches")
        return Decision(cand, "uncertain", value, reasons)
    return Decision(cand, "reject", value, ["different_product"])
