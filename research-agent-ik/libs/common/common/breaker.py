"""Circuit breaker with state in Redis, so every replica sees the same state (Stage 4)."""
import time

from .errors import CircuitOpen
from .settings import settings


class RedisBreaker:
    """closed -> open after `fails` errors within `window` s; open -> one half-open probe after `cooldown` s."""

    def __init__(self, redis, name, fails=None, window=None, cooldown=None):
        self.r, self.name, self.k = redis, name, f"cb:{name}"
        self.fails = fails or settings.breaker_fails
        self.window = window or settings.breaker_window_s
        self.cooldown = cooldown or settings.breaker_cooldown_s

    async def state(self) -> str:
        opened = await self.r.get(self.k + ":open")
        if not opened:
            return "closed"
        return "open" if time.time() - float(opened) < self.cooldown else "half_open"

    async def before(self):
        s = await self.state()
        if s == "open":
            raise CircuitOpen(self.name.split(":")[-1])
        if s == "half_open" and not await self.r.set(self.k + ":probe", 1, nx=True, ex=self.cooldown):
            raise CircuitOpen(self.name.split(":")[-1])

    async def success(self):
        await self.r.delete(self.k + ":open", self.k + ":probe", self.k + ":fails")

    async def failure(self):
        n = await self.r.incr(self.k + ":fails")
        await self.r.expire(self.k + ":fails", self.window)
        if n >= self.fails or await self.state() == "half_open":
            await self.r.set(self.k + ":open", time.time())
            await self.r.delete(self.k + ":probe")