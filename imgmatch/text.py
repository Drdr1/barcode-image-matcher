"""Text normalisation and pack-size parsing for product names.

Serbian catalogs mix Latin and Cyrillic and write the same size many ways
("500g", "0,5 kg", "500 gr", "6x0,33l"). Everything here turns those into
one comparable form.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e",
    "ж": "ž", "з": "z", "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj",
    "м": "m", "н": "n", "њ": "nj", "о": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "ћ": "ć", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "č",
    "џ": "dž", "ш": "š",
}


def to_latin(s: str) -> str:
    """Serbian Cyrillic to Latin, keeping case."""
    out = []
    for ch in s:
        lo = ch.lower()
        if lo in _CYR:
            t = _CYR[lo]
            out.append(t.capitalize() if ch != lo else t)
        else:
            out.append(ch)
    return "".join(out)


def fold(s: str) -> str:
    """Lower-case Latin without diacritics; keeps digits, '.', ',' and '%'."""
    s = to_latin(s or "").lower().replace("đ", "dj")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("×", "x")
    return re.sub(r"[^a-z0-9%.,]+", " ", s).strip()


@dataclass(frozen=True)
class Quantity:
    count: int      # units in the pack (1 for a single item)
    amount: float   # size of one unit, in grams, millilitres or pieces
    unit: str       # "g", "ml" or "pcs"

    def same(self, other: "Quantity") -> bool:
        if self.unit != other.unit or self.count != other.count:
            return False
        return abs(self.amount - other.amount) <= 0.02 * max(self.amount, other.amount)

    @property
    def label(self) -> str:
        amount = f"{self.amount:g}{self.unit}"
        return f"{self.count}x{amount}" if self.count > 1 else amount


_UNITS = {
    "kg": ("g", 1000.0), "g": ("g", 1.0), "gr": ("g", 1.0),
    "l": ("ml", 1000.0), "lit": ("ml", 1000.0), "litar": ("ml", 1000.0),
    "dl": ("ml", 100.0), "cl": ("ml", 10.0), "ml": ("ml", 1.0),
    "kom": ("pcs", 1.0), "pcs": ("pcs", 1.0),
}
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(kg|gr|g|ml|cl|dl|litar|lit|l|kom|pcs)"
_MULTI = re.compile(rf"\b(\d+)\s*[x*]\s*{_NUM}\s*{_UNIT}\b")
_SINGLE = re.compile(rf"(?<![\d.,]){_NUM}\s*{_UNIT}\b")
_PACK = re.compile(r"\b(\d+)\s*-?\s*(?:pack|pak)\b")
_MULTIWORD = re.compile(r"\bmultipa(?:c)?k\b")
_PERCENT = re.compile(rf"{_NUM}\s*%")


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _mk(count: int, num: str, unit: str) -> Quantity:
    base, factor = _UNITS[unit]
    return Quantity(count, round(_num(num) * factor, 3), base)


def parse_quantities(text: str) -> list[Quantity]:
    """Every pack size mentioned in a text, in order of appearance."""
    t = fold(text)
    found: list[tuple[int, Quantity]] = []
    for m in _MULTI.finditer(t):
        found.append((m.start(), _mk(int(m.group(1)), m.group(2), m.group(3))))
    rest = _MULTI.sub(lambda m: " " * len(m.group(0)), t)
    pack = _PACK.search(rest)
    pack_count = int(pack.group(1)) if pack else 1
    for m in _SINGLE.finditer(rest):
        found.append((m.start(), _mk(pack_count, m.group(1), m.group(2))))
    return [q for _, q in sorted(found, key=lambda x: x[0])]


def parse_quantity(text: str) -> Quantity | None:
    qs = parse_quantities(text)
    return qs[0] if qs else None


def says_multipack(text: str) -> bool:
    t = fold(text)
    return bool(_MULTIWORD.search(t) or _PACK.search(t) or _MULTI.search(t))


def percents(text: str) -> set[float]:
    """Fat or strength percentages ("2,8%"), which separate variants."""
    return {_num(m.group(1)) for m in _PERCENT.finditer(fold(text))}


_STOP = {"sa", "od", "za", "i", "u", "na", "the", "and", "pack", "pak", "multipack",
         "multipak", "kom", "pcs", "cena", "akcija", "online", "prodaja", "kupi"}


def tokens(text: str) -> list[str]:
    """Meaningful words of a name, with sizes and percentages removed."""
    t = fold(text)
    t = _MULTI.sub(" ", t)
    t = _SINGLE.sub(" ", t)
    t = _PERCENT.sub(" ", t)
    t = _PACK.sub(" ", t)
    out = []
    for w in re.split(r"[^a-z0-9]+", t):
        if len(w) >= 2 and w not in _STOP:
            out.append(w)
    return out
