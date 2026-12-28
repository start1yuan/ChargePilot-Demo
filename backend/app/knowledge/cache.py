import json

from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry


class SessionCache:
    def __init__(self, settings):
        url = settings.redis_url.get_secret_value()
        self.client = (
            Redis.from_url(
                url,
                decode_responses=True,
                socket_timeout=1,
                socket_connect_timeout=1,
                retry=Retry(NoBackoff(), 0),
            )
            if url
            else None
        )
        self.status = "configured" if self.client else "not_configured"

    async def get(self, user_id, session_id, epoch, sequence):
        if not self.client:
            return None
        try:
            raw = await self.client.get(f"cp:session:{user_id}:{session_id}:{epoch}:{sequence}")
            self.status = "hit" if raw else "miss"
            return json.loads(raw) if raw else None
        except (RedisError, ValueError):
            self.status = "unavailable_sql_fallback"
            return None

    async def put(self, user_id, session_id, epoch, sequence, value):
        if self.client:
            try:
                await self.client.set(
                    f"cp:session:{user_id}:{session_id}:{epoch}:{sequence}",
                    json.dumps(value, ensure_ascii=False),
                    ex=300,
                )
            except RedisError:
                self.status = "unavailable_sql_fallback"

    async def invalidate(self, user_id):
        if self.client:
            try:
                async for key in self.client.scan_iter(match=f"cp:session:{user_id}:*"):
                    await self.client.delete(key)
            except RedisError:
                self.status = "unavailable_sql_fallback"

    async def close(self):
        if self.client:
            await self.client.aclose()
