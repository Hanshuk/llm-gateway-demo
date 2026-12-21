from fastapi.testclient import TestClient

from app.ledger import Ledger
from app.main import create_app
from app.providers import MockProvider, ProviderError
from app.ratelimit import InMemoryTokenBucket


class FailingProvider:
    name = "failing"
    model = "failing-1"
    cost_per_1k_tokens_usd = 0.001

    def complete(self, messages, model=None):
        raise ProviderError("simulated outage")


class PaidMockProvider(MockProvider):
    name = "paid-mock"
    cost_per_1k_tokens_usd = 1.0  # $1 per 1k tokens, easy budget maths


def make_client(providers=None, budgets=None, capacity=20, refill=1.0):
    app = create_app(
        providers=providers if providers is not None else [MockProvider()],
        ledger=Ledger(budgets or {"alpha": 10.0, "beta": 2.0}),
        rate_limiter=InMemoryTokenBucket(capacity, refill),
    )
    return TestClient(app)


def chat(client, team="alpha", text="hello gateway"):
    return client.post("/v1/chat", json={
        "team_id": team,
        "messages": [{"role": "user", "content": text}],
    })


def test_health_reports_providers():
    resp = make_client().get("/health")
    assert resp.status_code == 200
    assert resp.json()["providers"] == ["mock"]


def test_chat_via_mock_provider():
    resp = chat(make_client())
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "mock"
    assert body["attempts"] == ["mock"]
    assert "hello gateway" in body["message"]["content"]
    assert body["usage"]["total_tokens"] > 0
    assert body["usage"]["cost_usd"] == 0.0


def test_mock_is_deterministic():
    client = make_client()
    first = chat(client).json()["message"]["content"]
    second = chat(client).json()["message"]["content"]
    assert first == second


def test_failover_to_next_provider():
    client = make_client(providers=[FailingProvider(), MockProvider()])
    resp = chat(client)
    assert resp.status_code == 200
    assert resp.json()["provider"] == "mock"
    assert resp.json()["attempts"] == ["failing", "mock"]


def test_all_providers_failing_returns_502():
    client = make_client(providers=[FailingProvider()])
    assert chat(client).status_code == 502


def test_unknown_team_404():
    assert chat(make_client(), team="nope").status_code == 404


def test_rate_limit_returns_429():
    client = make_client(capacity=2, refill=0.0)
    assert chat(client).status_code == 200
    assert chat(client).status_code == 200
    assert chat(client).status_code == 429


def test_rate_limit_is_per_team():
    client = make_client(capacity=1, refill=0.0)
    assert chat(client, team="alpha").status_code == 200
    assert chat(client, team="alpha").status_code == 429
    assert chat(client, team="beta").status_code == 200


def test_budget_exhaustion_returns_402():
    # Zero budget: even the rough pre-flight estimate cannot be covered
    # once a long prompt makes the estimate positive.
    client = make_client(providers=[PaidMockProvider()], budgets={"alpha": 0.0})
    assert chat(client, text="x " * 500).status_code == 402


def test_usage_ledger_tracks_spend_and_tokens():
    client = make_client(providers=[PaidMockProvider()], budgets={"alpha": 10.0})
    chat(client)
    chat(client)
    usage = client.get("/v1/teams/alpha/usage").json()
    assert usage["requests"] == 2
    assert usage["spent_usd"] > 0
    assert usage["remaining_usd"] < 10.0
    assert usage["requests_by_provider"] == {"paid-mock": 2}
    assert usage["prompt_tokens"] > 0


def test_usage_unknown_team_404():
    assert make_client().get("/v1/teams/nope/usage").status_code == 404


def test_metrics_prometheus_format():
    client = make_client(providers=[FailingProvider(), MockProvider()])
    chat(client)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "llm_gateway_requests_total 1" in resp.text
    assert "llm_gateway_failovers_total 1" in resp.text
    assert 'llm_gateway_provider_requests_total{provider="mock"} 1' in resp.text


def test_empty_messages_rejected():
    resp = make_client().post("/v1/chat", json={"team_id": "alpha", "messages": []})
    assert resp.status_code == 422
