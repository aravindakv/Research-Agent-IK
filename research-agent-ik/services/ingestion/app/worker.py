"""ingestion-worker: consumes ingest:jobs with a consumer group, so you can run N replicas (Stage 2).

    python -m app.worker            # consume the stream forever
    python -m app.worker --once     # ingest the whole corpus directly (no stream), then exit
    python -m app.worker --watch    # also watch CORPUS_ROOT and enqueue changed files
"""
import argparse
import asyncio
import logging
import os
import socket
from pathlib import Path

import redis.asyncio as aioredis

from common.db import close_pool, init_pool
from common.llm import get_provider
from common.settings import settings

from .pipeline import ingest_file, iter_files

STREAM, GROUP = "ingest:jobs", "ingestion"
log = logging.getLogger("ingestion-worker")


async def consume(redis, provider, root: Path, stop: asyncio.Event | None = None, concurrency: int = 4):
    try:
        await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception:
        pass                                              # group exists
    name = f"{socket.gethostname()}-{os.getpid()}"
    sem = asyncio.Semaphore(concurrency)

    async def handle(msg_id, fields):
        async with sem:
            try:
                await ingest_file(Path(fields["path"]), root, provider, redis, force=fields.get("force") == "1")
                await redis.incr("ingest:done")
            except Exception as e:                        # poison files are acked and counted, never retried forever
                log.warning("ingest failed %s: %s", fields.get("path"), e)
                await redis.incr("ingest:failed")
            finally:
                await redis.xack(STREAM, GROUP, msg_id)

    while not (stop and stop.is_set()):
        resp = await redis.xreadgroup(GROUP, name, {STREAM: ">"}, count=32, block=1000)
        tasks = [handle(mid, f) for _, msgs in resp or [] for mid, f in msgs]
        if tasks:
            await asyncio.gather(*tasks)


async def ingest_all(redis, provider, root: Path, **filters) -> dict:
    stats = {"ingested": 0, "unchanged": 0, "failed": 0, "chunks": 0}
    for p in iter_files(root, **filters):
        try:
            r = await ingest_file(p, root, provider, redis)
            stats[r["status"]] += 1
            stats["chunks"] += r.get("chunks", 0)
        except Exception as e:
            log.warning("ingest failed %s: %s", p, e)
            stats["failed"] += 1
    return stats


def watch(root: Path, loop, redis):
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    class H(FileSystemEventHandler):
        def on_any_event(self, ev):
            if not ev.is_directory and ev.event_type in ("created", "modified", "moved"):
                path = getattr(ev, "dest_path", None) or ev.src_path
                asyncio.run_coroutine_threadsafe(redis.xadd(STREAM, {"path": path, "force": 0}), loop)
    obs = Observer()
    obs.schedule(H(), str(root), recursive=True)
    obs.start()
    return obs


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--tnt")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    await init_pool(settings.database_url, max_size=8)
    provider = get_provider(redis)
    root = Path(settings.corpus_root)
    try:
        if a.once:
            print(await ingest_all(redis, provider, root, tnt=a.tnt))
            return
        if a.watch:
            watch(root, asyncio.get_running_loop(), redis)
        await consume(redis, provider, root)
    finally:
        await close_pool()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())