"""Exact API cost of one model call, from the usage the API returns (no estimates).

Prices in USD per million tokens (Anthropic model docs, checked 2026-12-06). Thinking tokens are
billed as output and are already inside `output_tokens`. Cache writes use the 5-minute TTL
(1.25x input) unless the usage says 1 hour (2x input).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

PER_MTOK: dict[str, dict[str, Decimal]] = {
    "claude-sonnet-5-5": {"input": Decimal("2"), "output": Decimal("10"), "cache_read": Decimal("0.10")},
}  # fmt: skip
MILLION = Decimal(1_000_000)


def _prices(model: str | None) -> dict[str, Decimal]:
    for name, prices in PER_MTOK.items():
        if model and model.startswith(name):
            return prices
    raise KeyError(f"no price for model {model!r}: add it to app/ai/cost.py")


def call_cost(usage: dict[str, Any], model: str | None) -> Decimal:
    p = _prices(model)
    created = usage.get("cache_creation") or {}
    write_1h = int(created.get("ephemeral_1h_input_tokens") or 0)
    write_5m = int(usage.get("cache_creation_input_tokens") or 0) - write_1h
    total = (
        int(usage.get("input_tokens") or 0) * p["input"]
        + int(usage.get("output_tokens") or 0) * p["output"]
        + int(usage.get("cache_read_input_tokens") or 0) * p["cache_read"]
        + write_5m * p["input"] * Decimal("1.25")
        + write_1h * p["input"] * 2
    )
    return total / MILLION
