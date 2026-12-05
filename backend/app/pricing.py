"""Per-model token prices from config/pricing.toml, for costing model calls."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from app.config import REPO_ROOT

DEFAULT_PRICING_FILE = REPO_ROOT / "config" / "pricing.toml"


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    source: str

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (prompt_tokens * self.input + completion_tokens * self.output) / 1_000_000


def load_prices(path: Path = DEFAULT_PRICING_FILE) -> dict[str, Price]:
    """Model name -> price. An empty dict if the file is missing."""
    if not path.is_file():
        return {}
    raw = tomllib.loads(path.read_text())
    return {
        name: Price(float(p["input"]), float(p["output"]), str(p.get("source", "")))
        for name, p in raw.get("models", {}).items()
    }
