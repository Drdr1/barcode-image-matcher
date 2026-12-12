"""Optional second opinion for uncertain candidates.

The pipeline only calls a verifier for candidates the rules could not decide,
so a paid vision model sees a small share of the catalog. Plug one in by
passing any object with this method to Pipeline(verifier=...).
"""
from __future__ import annotations

from typing import Protocol


class Verifier(Protocol):
    async def verify(self, product, candidate, image) -> str:
        """Return "yes", "no" or "unsure". `image` is a PIL image."""
