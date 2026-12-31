"""JWT access/refresh tokens, Redis token-bucket rate limiting (Stage 5)."""
from __future__ import annotations

import time
import uuid

import jwt
from common.settings import settings
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ACCESS_TTL, REFRESH_TTL = 15 * 60, 7 * 86400
bearer = HTTPBearer(auto_error=False)


def issue(user: dict, typ: str = "access") -> tuple[str, str]:
    now = int(time.time())
    jti = uuid.uuid4().hex
    claims = {"sub": user["user_id"], "tnt": user["tnt_id"], "roles": list(user["roles"]),
              "clearance": user.get("clearance", "internal"), "programs": list(user.get("programs") or []),
              "typ": typ, "iat": now, "exp": now + (ACCESS_TTL if typ == "access" else REFRESH_TTL), "jti": jti}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256"), jti


def decode(token: str, typ: str = "access") -> dict:
    try:
        c = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "token expired")
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid token")
    if c.get("typ") != typ:
        raise HTTPException(401, "wrong token type")
    return c


async def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    if not cred:
        raise HTTPException(401, "missing bearer token")
    return decode(cred.credentials)


# Token bucket: KEYS[1]=bucket, ARGV = capacity, refill per second, now (s), cost. Returns {allowed, retry_after_ms}.
TOKEN_BUCKET = """
local cap, rate, now, cost = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local b = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens, ts = tonumber(b[1]) or cap, tonumber(b[2]) or now
tokens = math.min(cap, tokens + (now - ts) * rate)
local allowed = 0
local retry = 0
if tokens >= cost then tokens = tokens - cost; allowed = 1 else retry = math.ceil((cost - tokens) / rate * 1000) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 60)
return {allowed, retry}
"""


class RateLimiter:
    def __init__(self, redis):
        self.script = redis.register_script(TOKEN_BUCKET)

    async def check(self, key: str, per_minute: int, burst: int | None = None) -> int:
        """Returns 0 if allowed, else milliseconds to wait."""
        allowed, retry = await self.script(keys=[f"rl:{key}"],
                                           args=[burst or per_minute, per_minute / 60.0, time.time(), 1])
        return 0 if int(allowed) else int(retry)