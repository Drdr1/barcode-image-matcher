# barcode-image-matcher

A Python pipeline that finds the right product photo for each barcode in a retail catalog, built for catalogs where the same product appears in many stores under slightly different names.

It is designed around two costs: paying for image searches you did not need, and keeping a photo of the wrong pack (1 kg for a 500 g product, a six-pack for a single bottle).

## What it does

1. **Reduces the catalog to unique barcodes.** Rows are grouped by barcode, check digits are validated, and the pack size is read from the quantity column or the name. `500g`, `0,5 kg`, `500 gr` and `6x0,33l` are normalised; Serbian Cyrillic and Latin spellings compare equal. Barcodes whose stores disagree on the size are counted for review.
2. **Tries free sources before paid ones.** A free barcode database (Open Food Facts) is asked first. Paid image search (Serper `/images`) is called only for barcodes the free source could not settle, once per barcode.
3. **Rejects bad candidates before downloading anything.** Using only the titles, links and sizes the search returned: wrong pack size, multipack, another variant (different fat percentage, different number in the name), stock-photo sites, images reported as too small.
4. **Checks the image itself.** Broken files, real resolution, extreme aspect ratio, blank pictures. A picture that turns up for more than one barcode is treated as a placeholder and moved to "uncertain".
5. **Never guesses.** A candidate is `matched` only with the barcode on the source or with a confirmed pack size and a close name match. Everything else is `uncertain` (kept separately, with reasons) or `unmatched`. An optional verifier, for example a vision model, can be plugged in and is asked only about uncertain candidates.
6. **Survives interruptions.** Every API response and every decided barcode is committed to SQLite at once. A stopped run continues where it left off and never repeats a paid search. `--max-paid-calls` stops a run cleanly at a credit limit.
7. **Writes standard output.** WebP images (max 1000 px), `metadata.jsonl`, and `matched.csv`, `uncertain.csv`, `unmatched.csv` with the reasons for every decision.

API keys are read from the environment only and are never written to the cache or logs (there is a test for that).

## Try it

```bash
pip install -e ".[test]"
pytest -q                 # 18 tests
python -m imgmatch.demo   # runs against a built-in synthetic world, no network
```

On a real catalog (`barcode,name,quantity,price,store` columns):

```bash
export SERPER_API_KEY=...
imgmatch run --catalog catalog.csv --out out --sample 1000 --max-paid-calls 800
imgmatch run --catalog catalog.csv --out out        # full run; reuses everything from the sample
```

## Measured on the synthetic world

The demo builds a 41-store catalog and fake sources with a known answer for every barcode, then plants the traps a real run meets. Results of `python -m imgmatch.demo`:

| | |
|---|---|
| Catalog rows → unique barcodes | 2,698 → 600 (1 invalid barcode dropped) |
| Settled by the free source, no paid search | 242 of 600 |
| Paid searches | 358, none sent twice |
| Matched / uncertain / unmatched | 502 / 47 / 51 |
| Correct among matched | 501 of 502 (99.8%) |
| Barcodes that had a good image available, and were matched | 501 of 506 |
| Rejected before download | 168 wrong pack size, 119 multipack, 13 other variant, 14 stock-photo site |
| Rejected after download | 30 too small, 7 broken |
| Faults survived | 23 rate limits, 13 server errors, 14 timeouts, 1 crash mid-run |

The one wrong match is a shop's "no image" placeholder that was returned for a single barcode with a perfect title. Placeholders are caught when the same picture appears on two or more barcodes; a one-off needs a known-placeholder list or the verifier.

## What this does not show

- **These numbers are from planted data.** They show the method holds up against the traps listed above. Accuracy on a real catalog has to be measured on a hand-checked random sample, which is what the first milestone of a real project is for.
- **The Serper and Open Food Facts adapters have not been run against the live services.** Requests and responses follow their public documentation and are exercised here against local fakes.
- **Watermarks are filtered by source site, not by looking at pixels.** A pixel-level check belongs in the verifier step.
- **Store websites are not scraped.** Adding a store as a source means writing one more provider class.

## Layout

```
imgmatch/text.py       names, Cyrillic/Latin, pack-size parsing
imgmatch/catalog.py    unique barcodes from catalog rows
imgmatch/match.py      match / uncertain / reject rules and thresholds
imgmatch/providers.py  Open Food Facts, Serper, retries, response cache
imgmatch/images.py     image checks, hashing, WebP
imgmatch/pipeline.py   run loop, rate limits, resume, credit limit, exports
imgmatch/state.py      SQLite state and cache
imgmatch/demo.py       synthetic world and answer key
```
