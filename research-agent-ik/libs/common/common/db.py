"""asyncpg pool with pgvector, and tenant-scoped transactions for Postgres row-level security."""
from contextlib import asynccontextmanager

import asyncpg
from pgvector.asyncpg import register_vector

_pool: asyncpg.Pool | None = None


async def _init(con):
    await register_vector(con)


async def init_pool(dsn: str, min_size: int = 1, max_size: int = 10) -> asyncpg.Pool:
    global _pool
    _pool = await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size, init=_init)
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool not initialised")
    return _pool


async def close_pool():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def tenant_conn(ctx, p: asyncpg.Pool | None = None):
    """Transaction-scoped settings read by the RLS policies (reset at COMMIT/ROLLBACK, so pooling is safe)."""
    async with (p or pool()).acquire() as con, con.transaction():
        await con.execute(
            "SELECT set_config('app.tnt_id', $1, true), set_config('app.user_id', $2, true), "
            "set_config('app.roles', $3, true)",
            ctx.tnt_id, ctx.user_id or "", ",".join(ctx.roles or []))
        yield con