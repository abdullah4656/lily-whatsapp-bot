from decimal import Decimal

import pytest

from app.ai.cost import call_cost


def test_sonnet_call_cost_counts_every_token_kind():
    usage = {"input_tokens": 1_000, "output_tokens": 500, "cache_read_input_tokens": 10_000,
             "cache_creation_input_tokens": 4_000}  # fmt: skip
    # 1000×2 + 500×10 + 10000×0.10 + 4000×2×1.25 = 2000 + 5000 + 1000 + 10000 per million
    assert call_cost(usage, "claude-sonnet-5-5") == Decimal("0.018")


def test_one_hour_cache_writes_cost_double():
    usage = {
        "cache_creation_input_tokens": 1_000,
        "cache_creation": {"ephemeral_1h_input_tokens": 1_000},
    }
    assert call_cost(usage, "claude-sonnet-5-5") == Decimal("0.004")


def test_unknown_model_is_refused_not_guessed():
    with pytest.raises(KeyError):
        call_cost({"input_tokens": 1}, "claude-unknown")
