"""Image checks and conversion to a standard WebP."""
from __future__ import annotations

import io

from PIL import Image, ImageStat

from .match import Config

Image.MAX_IMAGE_PIXELS = 40_000_000


class BadImage(Exception):
    """The downloaded file is not a usable product picture."""


def inspect(data: bytes, cfg: Config) -> tuple[Image.Image, dict]:
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as exc:  # truncated, not an image, decompression bomb
        raise BadImage("broken_image") from exc
    w, h = im.size
    if min(w, h) < cfg.min_side:
        raise BadImage("low_resolution")
    if max(w, h) / min(w, h) > cfg.max_aspect:
        raise BadImage("bad_aspect")
    gray = im.convert("L")
    if ImageStat.Stat(gray.resize((64, 64))).stddev[0] < cfg.min_stddev:
        raise BadImage("blank_image")
    return im, {"width": w, "height": h, "dhash": dhash(gray)}


def dhash(gray: Image.Image) -> str:
    """64-bit difference hash: equal for the same picture at any size."""
    px = gray.resize((9, 8), Image.LANCZOS).tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return f"{bits:016x}"


def to_webp(im: Image.Image, cfg: Config) -> bytes:
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.split()[-1])
        im = base
    else:
        im = im.convert("RGB")
    im.thumbnail((cfg.webp_max_side, cfg.webp_max_side), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "WEBP", quality=cfg.webp_quality, method=4)
    return out.getvalue()
