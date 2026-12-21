# LLM Gateway with Smart Fallbacks

One proxy every LLM call runs through: per-team budgets, rate limits, and
automatic provider failover, with a usage/cost ledger and Prometheus metrics.

> **Honest status:** personal demo built in December 2026 to explore LLM
> infrastructure patterns. It is **not a production system**, has no real
> users, and makes **no measured performance or savings claims**. By default
> it talks to a deterministic mock provider, so it runs with no API keys.

## Why a gateway

When several teams call LLM providers directly, nobody owns the bill, the
rate limit, or the outage. A gateway centralises those concerns: every call
is attributed to a team, checked against that team's budget and rate limit,
routed to a provider, failed over to the next provider on error, and recorded
in a ledger with token and cost accounting.

## Features

- **Provider adapters with one shape** — OpenAI, Anthropic, Ollama, and a
  deterministic offline mock (the default). Any adapter failure raises
  `ProviderError` and the gateway tries the next provider in
  `PROVIDER_ORDER`; the response lists every attempt.
- **Per-team budgets** — pre-flight estimate check (HTTP 402 when exhausted),
  exact debit after the call using reported token usage.
- **Per-team rate limiting** — token bucket. Redis-backed (atomic Lua
  refill-and-consume, shared across replicas) when `REDIS_URL` is set and
  reachable; in-memory fallback so the demo runs with zero setup.
- **Usage/cost ledger** — requests, prompt/completion tokens, spend, and
  per-provider counts per team (`GET /v1/teams/{team_id}/usage`).
- **Observability** — Prometheus text metrics at `/metrics` (requests,
  failovers, rate-limited, budget-rejected, provider errors, per-provider
  counts) and structured JSON logs with request IDs and latency.
- **Docker Compose stack** — gateway + Redis + Prometheus + Grafana with a
  provisioned datasource and starter dashboard.

## Quick start (no keys, no Docker)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

```bash
curl -s localhost:8000/v1/chat -H 'content-type: application/json' -d '{
  "team_id": "alpha",
  "messages": [{"role": "user", "content": "hello gateway"}]
}'
curl -s localhost:8000/v1/teams/alpha/usage
curl -s localhost:8000/metrics
```

## With Docker (Redis + Prometheus + Grafana)

```bash
docker compose up --build
# gateway  http://localhost:8000/health
# grafana  http://localhost:3000  (admin / admin)
# prometheus http://localhost:9090
```

## Real providers + failover

```bash
PROVIDER_ORDER=openai,anthropic,ollama,mock \
OPENAI_API_KEY=... ANTHROPIC_API_KEY=... \
uvicorn app.main:app
```

Providers are tried left to right; a missing key, timeout, or HTTP error
fails over to the next entry. Ending the chain with `mock` guarantees an
answer in a demo, but obviously not a real one — drop it outside demos.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PROVIDER_ORDER` | `mock` | Comma-separated failover chain |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | — | Provider credentials |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Self-hosted Ollama |
| `REDIS_URL` | unset | Enables Redis token buckets; unset = in-memory |
| `RATE_LIMIT_CAPACITY` | `20` | Bucket size per team |
| `RATE_LIMIT_REFILL_PER_SECOND` | `1` | Bucket refill rate |
| `TEAM_BUDGETS_JSON` | `{"alpha": 10, "beta": 2}` | Team budgets in USD |

## API

- `POST /v1/chat` — `{team_id, messages[], model?}` → provider, model,
  attempts, message, usage (tokens + cost), remaining budget, latency.
  Errors: 404 unknown team, 429 rate limited, 402 budget exhausted,
  502 all providers failed.
- `GET /v1/teams/{team_id}/usage` — ledger view for a team.
- `GET /health`, `GET /metrics`.

## Tests

```bash
python -m pytest -q
```

Covers mock determinism, failover, all-providers-down (502), per-team rate
limiting (429), budget exhaustion (402), ledger accounting, metrics format,
and the token-bucket/ledger/provider units. CI runs the same suite on every
push (`.github/workflows/ci.yml`).

## Limitations (demo, not production)

- Ledger and fallback rate limiter are **in-memory**: state resets on
  restart and is not shared across replicas (Redis fixes the limiter; the
  ledger would need Postgres with an append-only table).
- No authentication — `team_id` is trusted from the request body. A real
  gateway issues per-team API keys and derives the team from the key.
- No streaming responses, no request/response caching, no content filtering.
- Cost rates in the adapters are illustrative blended demo numbers, not
  provider pricing; token counts for the mock are word-based estimates.
- Budget pre-flight uses a rough prompt-size estimate, so a team can
  slightly overshoot on the final call before the 402 kicks in.
- Grafana ships with the default `admin/admin` password for local use only.
