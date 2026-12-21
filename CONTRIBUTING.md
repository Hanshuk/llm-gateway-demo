# Contributing

Thanks for looking at this demo. It is a personal learning project
(December 2026), not a production system — contributions that keep that
honest framing are welcome.

## Run it locally (no API keys needed)

The default provider is a deterministic mock, so everything works offline:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Then try:

```bash
curl -s localhost:8000/v1/chat -H 'content-type: application/json' -d '{
  "team_id": "alpha",
  "messages": [{"role": "user", "content": "hello gateway"}]
}'
curl -s localhost:8000/v1/teams/alpha/usage
curl -s localhost:8000/metrics
```

For the full stack (gateway + Redis + Prometheus + Grafana):

```bash
docker compose up --build
```

## Run the tests

```bash
python -m pytest -q
```

The suite covers mock determinism, provider failover, all-providers-down
(502), per-team rate limiting (429), budget exhaustion (402), ledger
accounting, and metrics format. CI runs the same suite on every push.

## Making changes

- Keep the mock provider as the default; real providers (OpenAI,
  Anthropic, Ollama) are opt-in via `PROVIDER_ORDER` and API keys.
- Add or update tests for behaviour changes, especially around budgets,
  rate limiting, and failover ordering.
- Do not commit API keys or a real `.env` file — use `.env.example` as
  the template.
- Note the known limitations in the README (in-memory ledger, no auth)
  before proposing production-style changes.
