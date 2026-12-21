"""Per-team token-bucket rate limiting.

Production shape: buckets live in Redis so every gateway replica shares one
limit. Local/demo shape: if REDIS_URL is unset or Redis is unreachable, fall
back to an in-process bucket so the demo still runs with zero setup. The
fallback is per-process only and is called out in the README limitations.
"""
from __future__ import annotations

import os
import time


class InMemoryTokenBucket:
    def __init__(self, capacity: int, refill_per_second: float):
        self.capacity = capacity
        self.refill = refill_per_second
        self._buckets: dict[str, tuple[float, float]] = {}  # team -> (tokens, ts)

    def allow(self, team_id: str, cost: int = 1) -> bool:
        now = time.monotonic()
        tokens, ts = self._buckets.get(team_id, (float(self.capacity), now))
        tokens = min(self.capacity, tokens + (now - ts) * self.refill)
        if tokens >= cost:
            self._buckets[team_id] = (tokens - cost, now)
            return True
        self._buckets[team_id] = (tokens, now)
        return False


# Atomic refill-and-consume so concurrent replicas cannot overspend a bucket.
_REDIS_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local now = tonumber(ARGV[4])
local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1]) or capacity
local ts = tonumber(data[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - ts) * refill)
local allowed = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
end
redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, 3600)
return allowed
"""


class RedisTokenBucket:
    def __init__(self, client, capacity: int, refill_per_second: float):
        self.client = client
        self.capacity = capacity
        self.refill = refill_per_second
        self._script = client.register_script(_REDIS_LUA)

    def allow(self, team_id: str, cost: int = 1) -> bool:
        result = self._script(
            keys=[f"ratelimit:{team_id}"],
            args=[self.capacity, self.refill, cost, time.time()],
        )
        return bool(result)


def build_rate_limiter(capacity: int, refill_per_second: float):
    """Redis when configured and reachable, in-memory otherwise."""
    redis_url = os.getenv("REDIS_URL")
    if redis_url:
        try:
            import redis

            client = redis.Redis.from_url(redis_url, socket_connect_timeout=2)
            client.ping()
            return RedisTokenBucket(client, capacity, refill_per_second)
        except Exception:
            pass  # demo fallback; see module docstring
    return InMemoryTokenBucket(capacity, refill_per_second)
