"""LLM Gateway — one proxy every LLM call runs through.

Personal demo (Dec 2026). Per-team budgets and rate limits, automatic
provider failover, a usage/cost ledger, Prometheus metrics, and structured
JSON logs. Defaults to a deterministic mock provider so it runs with no API
keys; set PROVIDER_ORDER=openai,anthropic,ollama,mock (plus keys) for real
providers, with later entries acting as fallbacks.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .ledger import Ledger
from .providers import ProviderError, build_providers
from .ratelimit import build_rate_limiter

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("llm-gateway")


def log_event(event: str, **fields) -> None:
    logger.info(json.dumps({"event": event, **fields}))


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    team_id: str
    messages: list[Message] = Field(min_length=1)
    model: str | None = None


def _team_budgets() -> dict[str, float]:
    raw = os.getenv("TEAM_BUDGETS_JSON")
    if raw:
        return {str(k): float(v) for k, v in json.loads(raw).items()}
    return {"alpha": 10.0, "beta": 2.0}


def create_app(providers=None, ledger: Ledger | None = None, rate_limiter=None) -> FastAPI:
    app = FastAPI(title="LLM Gateway (personal demo)", version="0.1.0")

    order = os.getenv("PROVIDER_ORDER", "mock").split(",")
    app.state.providers = providers if providers is not None else build_providers(order)
    app.state.ledger = ledger if ledger is not None else Ledger(_team_budgets())
    app.state.rate_limiter = rate_limiter if rate_limiter is not None else build_rate_limiter(
        capacity=int(os.getenv("RATE_LIMIT_CAPACITY", "20")),
        refill_per_second=float(os.getenv("RATE_LIMIT_REFILL_PER_SECOND", "1")),
    )
    # Simple counters rendered by /metrics in Prometheus text format.
    app.state.counters = {
        "requests_total": 0,
        "failovers_total": 0,
        "rate_limited_total": 0,
        "budget_rejected_total": 0,
        "provider_errors_total": 0,
    }
    app.state.provider_requests: dict[str, int] = {}

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "providers": [p.name for p in app.state.providers],
            "rate_limiter": type(app.state.rate_limiter).__name__,
        }

    @app.post("/v1/chat")
    def chat(req: ChatRequest, request: Request):
        request_id = uuid.uuid4().hex[:12]
        started = time.monotonic()
        account = app.state.ledger.get(req.team_id)
        if account is None:
            raise HTTPException(status_code=404, detail=f"unknown team: {req.team_id}")

        if not app.state.rate_limiter.allow(req.team_id):
            app.state.counters["rate_limited_total"] += 1
            log_event("rate_limited", request_id=request_id, team_id=req.team_id)
            raise HTTPException(status_code=429, detail="rate limit exceeded for team")

        # Pre-flight budget check on a rough estimate; exact debit after.
        prompt_chars = sum(len(m.content) for m in req.messages)
        estimated_cost = (prompt_chars / 4 / 1000) * 0.001
        if not app.state.ledger.has_budget(req.team_id, estimated_cost):
            app.state.counters["budget_rejected_total"] += 1
            log_event("budget_rejected", request_id=request_id, team_id=req.team_id,
                      remaining_usd=account.remaining_usd)
            raise HTTPException(status_code=402, detail="team budget exhausted")

        messages = [m.model_dump() for m in req.messages]
        attempts: list[str] = []
        last_error: Exception | None = None
        for provider in app.state.providers:
            attempts.append(provider.name)
            try:
                result = provider.complete(messages, model=req.model)
            except ProviderError as exc:
                last_error = exc
                app.state.counters["provider_errors_total"] += 1
                log_event("provider_error", request_id=request_id,
                          provider=provider.name, error=str(exc))
                continue
            if len(attempts) > 1:
                app.state.counters["failovers_total"] += 1
            cost = result.total_tokens / 1000 * provider.cost_per_1k_tokens_usd
            updated = app.state.ledger.debit(
                req.team_id, result.provider,
                result.prompt_tokens, result.completion_tokens, cost,
            )
            app.state.counters["requests_total"] += 1
            app.state.provider_requests[result.provider] = (
                app.state.provider_requests.get(result.provider, 0) + 1
            )
            latency_ms = round((time.monotonic() - started) * 1000, 2)
            log_event("chat_completed", request_id=request_id, team_id=req.team_id,
                      provider=result.provider, model=result.model,
                      attempts=attempts, total_tokens=result.total_tokens,
                      cost_usd=round(cost, 6), latency_ms=latency_ms)
            return {
                "request_id": request_id,
                "provider": result.provider,
                "model": result.model,
                "attempts": attempts,
                "message": {"role": "assistant", "content": result.text},
                "usage": {
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "total_tokens": result.total_tokens,
                    "cost_usd": round(cost, 6),
                },
                "team_remaining_budget_usd": updated.remaining_usd,
                "latency_ms": latency_ms,
            }

        log_event("all_providers_failed", request_id=request_id,
                  team_id=req.team_id, attempts=attempts)
        raise HTTPException(
            status_code=502,
            detail=f"all providers failed ({', '.join(attempts)}): {last_error}",
        )

    @app.get("/v1/teams/{team_id}/usage")
    def team_usage(team_id: str):
        account = app.state.ledger.get(team_id)
        if account is None:
            raise HTTPException(status_code=404, detail=f"unknown team: {team_id}")
        return account.as_dict()

    @app.get("/metrics")
    def metrics():
        lines = [
            "# HELP llm_gateway_requests_total Successful chat requests.",
            "# TYPE llm_gateway_requests_total counter",
        ]
        for name, value in app.state.counters.items():
            lines.append(f"llm_gateway_{name} {value}")
        for provider, value in sorted(app.state.provider_requests.items()):
            lines.append(
                f'llm_gateway_provider_requests_total{{provider="{provider}"}} {value}'
            )
        return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    return app


app = create_app()
