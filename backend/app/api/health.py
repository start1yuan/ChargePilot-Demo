import asyncio

import httpx
from redis.asyncio import Redis
from sqlalchemy import text

EXPECTED_REVISION = "0006_knowledge"


async def probe_database(engine):
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
        revision = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        if revision != EXPECTED_REVISION:
            return {"status": "error", "code": "MIGRATION_REQUIRED"}
        result = {"status": "ok", "dialect": engine.dialect.name, "revision": revision}
        if engine.dialect.name == "postgresql":
            result["postgis"] = (await conn.execute(text("SELECT PostGIS_Lib_Version()"))).scalar()
        return result


async def probe_redis(url):
    async with Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2) as client:
        await client.ping()
    return {"status": "ok"}


async def probe_qdrant(url):
    async with httpx.AsyncClient(timeout=2, follow_redirects=False) as client:
        response = await client.get(url.rstrip("/") + "/readyz")
        response.raise_for_status()
    return {"status": "ok"}


async def readiness(settings, engine):
    async def safe(coro):
        try:
            return await asyncio.wait_for(coro, timeout=3)
        except Exception:
            # Database URLs and remote response bodies can contain credentials.
            return {"status": "error", "code": "DEPENDENCY_UNAVAILABLE"}

    tasks = {"database": safe(probe_database(engine))}
    redis_url = settings.redis_url.get_secret_value()
    if redis_url:
        tasks["redis"] = safe(probe_redis(redis_url))
    if settings.qdrant_url:
        tasks["qdrant"] = safe(probe_qdrant(settings.qdrant_url))
    values = await asyncio.gather(*tasks.values())
    components = dict(zip(tasks, values, strict=True))
    for optional in ("redis", "qdrant"):
        components.setdefault(optional, {"status": "not_configured"})
    ok = all(item["status"] == "ok" for item in values)
    return {"status": "ready" if ok else "not_ready", "components": components}
