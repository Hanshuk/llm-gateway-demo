"""Per-team budget + usage/cost ledger (in-memory for the demo).

A real deployment would persist this in Postgres with an append-only table;
here it is a dict guarded by a lock, which is enough to demonstrate the
budget check -> serve -> debit flow and to back the usage endpoint.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class TeamAccount:
    team_id: str
    budget_usd: float
    spent_usd: float = 0.0
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    by_provider: dict[str, int] = field(default_factory=dict)

    @property
    def remaining_usd(self) -> float:
        return round(self.budget_usd - self.spent_usd, 6)

    def as_dict(self) -> dict:
        return {
            "team_id": self.team_id,
            "budget_usd": self.budget_usd,
            "spent_usd": round(self.spent_usd, 6),
            "remaining_usd": self.remaining_usd,
            "requests": self.requests,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "requests_by_provider": dict(self.by_provider),
        }


class Ledger:
    def __init__(self, budgets: dict[str, float]):
        self._lock = threading.Lock()
        self._accounts = {tid: TeamAccount(tid, budget) for tid, budget in budgets.items()}

    def get(self, team_id: str) -> TeamAccount | None:
        return self._accounts.get(team_id)

    def has_budget(self, team_id: str, estimated_cost_usd: float) -> bool:
        account = self._accounts.get(team_id)
        return account is not None and account.remaining_usd >= estimated_cost_usd

    def debit(self, team_id: str, provider: str, prompt_tokens: int,
              completion_tokens: int, cost_usd: float) -> TeamAccount:
        with self._lock:
            account = self._accounts[team_id]
            account.spent_usd += cost_usd
            account.requests += 1
            account.prompt_tokens += prompt_tokens
            account.completion_tokens += completion_tokens
            account.by_provider[provider] = account.by_provider.get(provider, 0) + 1
            return account
