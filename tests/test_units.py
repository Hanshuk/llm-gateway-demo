import pytest

from app.ledger import Ledger
from app.providers import MockProvider, ProviderError, build_providers
from app.ratelimit import InMemoryTokenBucket


def test_token_bucket_refills():
    import time

    bucket = InMemoryTokenBucket(capacity=1, refill_per_second=100.0)
    assert bucket.allow("alpha")
    assert not bucket.allow("alpha")  # bucket empty
    time.sleep(0.02)  # 100/s refill -> ~2 tokens, capped at capacity 1
    assert bucket.allow("alpha")


def test_token_bucket_blocks_when_empty():
    bucket = InMemoryTokenBucket(capacity=1, refill_per_second=0.0)
    assert bucket.allow("alpha")
    assert not bucket.allow("alpha")


def test_ledger_debit_and_remaining():
    ledger = Ledger({"alpha": 5.0})
    assert ledger.has_budget("alpha", 5.0)
    assert not ledger.has_budget("alpha", 5.01)
    account = ledger.debit("alpha", "mock", 10, 5, 1.25)
    assert account.remaining_usd == 3.75
    assert account.requests == 1


def test_build_providers_order_and_unknown():
    providers = build_providers(["openai", "mock"])
    assert [p.name for p in providers] == ["openai", "mock"]
    with pytest.raises(ValueError):
        build_providers(["nope"])


def test_real_provider_without_key_fails_cleanly():
    # No key -> ProviderError (which the gateway treats as failover),
    # never a crash or a silent empty answer.
    provider = build_providers(["openai"])[0]
    provider.api_key = None
    with pytest.raises(ProviderError):
        provider.complete([{"role": "user", "content": "hi"}])


def test_mock_usage_counts():
    result = MockProvider().complete([{"role": "user", "content": "one two three"}])
    assert result.prompt_tokens == 3
    assert result.total_tokens == result.prompt_tokens + result.completion_tokens
