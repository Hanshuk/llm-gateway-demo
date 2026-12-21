"""Provider adapters.

Every adapter returns the same shape so the gateway can fail over between
providers without the caller caring which one answered. The mock provider is
the default: deterministic, offline, and key-free, which is what makes the
demo (and the test suite) runnable anywhere.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

import httpx


class ProviderError(Exception):
    """Raised when a provider cannot serve a request; triggers failover."""


@dataclass
class ProviderResult:
    provider: str
    model: str
    text: str
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _estimate_tokens(text: str) -> int:
    # Rough word-based estimate; real providers report their own usage.
    return max(1, len(text.split()))


class MockProvider:
    """Deterministic offline provider used by default and in tests."""

    name = "mock"
    model = "mock-1"
    cost_per_1k_tokens_usd = 0.0

    def complete(self, messages: list[dict], model: str | None = None) -> ProviderResult:
        prompt = "\n".join(m.get("content", "") for m in messages)
        digest = hashlib.sha256(prompt.encode()).hexdigest()[:8]
        last = messages[-1].get("content", "") if messages else ""
        text = f"[mock:{digest}] Echoing your last message: {last}"
        return ProviderResult(
            provider=self.name,
            model=model or self.model,
            text=text,
            prompt_tokens=_estimate_tokens(prompt),
            completion_tokens=_estimate_tokens(text),
        )


class OpenAIProvider:
    name = "openai"
    model = "gpt-4o-mini"
    cost_per_1k_tokens_usd = 0.0006  # illustrative blended demo rate, not a quote

    def __init__(self, api_key: str | None = None, base_url: str = "https://api.openai.com/v1"):
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.base_url = base_url.rstrip("/")

    def complete(self, messages: list[dict], model: str | None = None) -> ProviderResult:
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY not set")
        chosen = model or self.model
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": chosen, "messages": messages},
                timeout=30,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"openai request failed: {exc}") from exc
        data = resp.json()
        usage = data.get("usage", {})
        return ProviderResult(
            provider=self.name,
            model=chosen,
            text=data["choices"][0]["message"]["content"],
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
        )


class AnthropicProvider:
    name = "anthropic"
    model = "claude-3-5-haiku-latest"
    cost_per_1k_tokens_usd = 0.001  # illustrative blended demo rate, not a quote

    def __init__(self, api_key: str | None = None, base_url: str = "https://api.anthropic.com/v1"):
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        self.base_url = base_url.rstrip("/")

    def complete(self, messages: list[dict], model: str | None = None) -> ProviderResult:
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY not set")
        chosen = model or self.model
        # Anthropic takes the system prompt separately from the turn list.
        system = "\n".join(m["content"] for m in messages if m.get("role") == "system")
        turns = [m for m in messages if m.get("role") != "system"]
        payload: dict = {"model": chosen, "max_tokens": 1024, "messages": turns}
        if system:
            payload["system"] = system
        try:
            resp = httpx.post(
                f"{self.base_url}/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                },
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"anthropic request failed: {exc}") from exc
        data = resp.json()
        usage = data.get("usage", {})
        text = "".join(block.get("text", "") for block in data.get("content", []))
        return ProviderResult(
            provider=self.name,
            model=chosen,
            text=text,
            prompt_tokens=int(usage.get("input_tokens", 0)),
            completion_tokens=int(usage.get("output_tokens", 0)),
        )


class OllamaProvider:
    name = "ollama"
    model = "llama3.1"
    cost_per_1k_tokens_usd = 0.0  # self-hosted; electricity not metered here

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")

    def complete(self, messages: list[dict], model: str | None = None) -> ProviderResult:
        chosen = model or self.model
        try:
            resp = httpx.post(
                f"{self.base_url}/api/chat",
                json={"model": chosen, "messages": messages, "stream": False},
                timeout=60,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"ollama request failed: {exc}") from exc
        data = resp.json()
        return ProviderResult(
            provider=self.name,
            model=chosen,
            text=data.get("message", {}).get("content", ""),
            prompt_tokens=int(data.get("prompt_eval_count", 0)),
            completion_tokens=int(data.get("eval_count", 0)),
        )


def build_providers(order: list[str]) -> list:
    registry = {
        "mock": MockProvider,
        "openai": OpenAIProvider,
        "anthropic": AnthropicProvider,
        "ollama": OllamaProvider,
    }
    providers = []
    for name in order:
        cls = registry.get(name.strip().lower())
        if cls is None:
            raise ValueError(f"unknown provider: {name}")
        providers.append(cls())
    if not providers:
        raise ValueError("at least one provider is required")
    return providers
