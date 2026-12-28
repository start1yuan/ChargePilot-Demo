"""Process-local, bounded TTL/LRU cache with singleflight; never used for business writes."""

import asyncio
import json
import time
from collections import Counter, OrderedDict
from copy import deepcopy

from backend.app.agent.performance import count


class CacheUnavailable(RuntimeError):
    pass


class BoundedCache:
    def __init__(
        self, name, entries, max_bytes, ttl, *, clock=time.monotonic, clone=deepcopy, sizer=None
    ):
        self.name, self.entries, self.max_bytes, self.ttl = name, entries, max_bytes, ttl
        self.clock, self.clone = clock, clone
        self.sizer = sizer or (
            lambda v: len(json.dumps(v, ensure_ascii=False, default=str).encode())
        )
        self.values, self.pending = OrderedDict(), {}
        self.bytes = 0
        self.generation = 0
        self.stats = Counter()
        self.available = True

    def record(self, event):
        self.stats[event] += 1
        count(self.name + "." + event)

    def clear(self):
        self.record("invalidations")
        self.values.clear()
        self.bytes = 0
        self.generation += 1

    def discard(self, key, event):
        _, _, size = self.values.pop(key)
        self.bytes -= size
        self.record(event)

    async def get_or_load(self, key, loader):
        if not self.available:
            raise CacheUnavailable(self.name)
        cached = self.values.get(key)
        if cached and cached[0] > self.clock():
            self.values.move_to_end(key)
            self.record("hits")
            return self.clone(cached[1])
        if cached:
            self.discard(key, "expired")
        if key in self.pending:
            self.record("singleflight_merges")
            return self.clone(await asyncio.shield(self.pending[key]))
        if len(self.pending) >= min(self.entries, 8):
            self.record("capacity_bypass")
            return await loader()
        self.record("misses")
        generation = self.generation

        async def load():
            self.record("computations")
            value = await loader()
            try:
                size = self.sizer(value)
            except Exception:
                # A cache storage failure must not discard a valid authoritative result.
                self.record("storage_bypass")
                return value
            if size <= self.max_bytes and generation == self.generation:
                while self.values and (
                    len(self.values) >= self.entries or self.bytes + size > self.max_bytes
                ):
                    self.discard(next(iter(self.values)), "evictions")
                self.values[key] = (self.clock() + self.ttl, value, size)
                self.bytes += size
            return value

        task = asyncio.create_task(load())
        self.pending[key] = task

        def done(finished):
            if self.pending.get(key) is finished:
                self.pending.pop(key, None)
            if not finished.cancelled():
                finished.exception()  # Also consume failures when all waiters were cancelled.

        task.add_done_callback(done)
        return self.clone(await asyncio.shield(task))

    async def close(self):
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.clear()
