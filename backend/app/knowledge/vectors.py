"""Actual CPU embeddings and Qdrant (local development or configured server)."""

import asyncio
import hashlib
import json
from functools import lru_cache
from pathlib import Path
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.performance import count, current, measured
from backend.app.core.bounded_cache import BoundedCache, CacheUnavailable
from backend.app.db.knowledge import SemanticVector
from backend.app.domain.service import transaction

_inference_lock = Lock()


@lru_cache(maxsize=1)
def load_cpu(model, path, revision):
    from fastembed import TextEmbedding

    asset = json.loads((Path(path) / ".chargepilot_revision.json").read_text(encoding="utf-8"))
    expected = next(v["sha256"] for v in asset["files"] if v["name"] == "model_optimized.onnx")
    with (Path(path) / "model_optimized.onnx").open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if asset["revision"] != revision or actual != expected:
        raise ValueError("EMBEDDING_REVISION_OR_CHECKSUM_MISMATCH")
    return TextEmbedding(
        model_name=model, specific_model_path=path, cache_dir=str(Path(path).parent), threads=1
    )


class Vectors:
    def __init__(self, engine, settings, embedder=None):
        self.engine, self.settings, self.embedder = engine, settings, embedder
        self.client = None
        self.lock = asyncio.Lock()
        self.embed_lock = asyncio.Lock()
        self.revisions = {}
        self.collection_revisions = {}
        self.embedding_cache = BoundedCache(
            "embedding_cache",
            settings.harness_cache_entries,
            settings.harness_cache_bytes,
            settings.harness_cache_ttl_seconds,
        )
        self.encoder_id = hashlib.sha256(
            (settings.embedding_cpu_model + "@" + settings.embedding_cpu_revision).encode()
        ).hexdigest()[:12]

    @measured("embedding")
    async def embed(self, texts, scope=None):
        count("embedding_queries", len(texts))
        if not self.settings.feature("embedding_cache"):
            return await self._encode(texts)
        perf = current.get()
        scope = scope or (getattr(perf, "user_scope", None) if perf else None) or "public_manuals"

        async def one(text):
            key = hashlib.sha256(
                (self.encoder_id + ":threads1:" + scope + ":" + text).encode()
            ).hexdigest()

            async def load():
                return (await self._encode([text]))[0]

            try:
                return await self.embedding_cache.get_or_load(key, load)
            except CacheUnavailable:
                count("embedding_cache.fallbacks")
                return await load()

        return await asyncio.gather(*(one(text) for text in texts))

    @measured("embedding.compute")
    async def _encode(self, texts):
        count("embedding_texts", len(texts))
        async with self.embed_lock:
            if self.embedder is None:
                path = Path(self.settings.embedding_cpu_path)
                if not (path / "model_optimized.onnx").is_file():
                    raise RuntimeError("EMBEDDING_NOT_PREPARED")
                self.embedder = await asyncio.to_thread(
                    load_cpu,
                    self.settings.embedding_cpu_model,
                    str(path),
                    self.settings.embedding_cpu_revision,
                )

            def run():
                with _inference_lock:
                    return [v.tolist() for v in self.embedder.embed(texts, batch_size=8)]

            return await asyncio.to_thread(run)

    @staticmethod
    def point_id(value):
        return str(uuid5(NAMESPACE_URL, "chargepilot:" + value))

    def collection_name(self, collection):
        return f"chargepilot_{collection}_{self.encoder_id}"

    async def put(self, identity, collection, revision, text, payload):
        source_revision = revision
        revision = self.encoder_id + ":" + revision
        payload = {**payload, "source_revision": source_revision}
        async with AsyncSession(self.engine) as s:
            old = await s.get(SemanticVector, identity)
            if old and old.revision == revision:
                return
        vector = (await self.embed([text], scope=payload.get("user_id", "public_manuals")))[0]
        async with transaction(self.engine) as s:
            row = await s.get(SemanticVector, identity)
            if row is None:
                s.add(
                    SemanticVector(
                        id=identity,
                        collection=collection,
                        revision=revision,
                        vector=vector,
                        payload=payload,
                    )
                )
            else:
                row.revision, row.vector, row.payload = revision, vector, payload

    async def remove(self, identity):
        async with transaction(self.engine) as s:
            value = await s.get(SemanticVector, identity)
            if value:
                await s.delete(value)
        if self.client:
            for collection in ("memory", "knowledge"):
                try:
                    await self.client.delete(
                        self.collection_name(collection), points_selector=[self.point_id(identity)]
                    )
                except Exception:
                    # SQL authority rechecks every recalled candidate; index deletion can retry.
                    pass

    async def _sync(self, collection):
        if self.client is None:
            if self.settings.vector_backend == "server":
                if not self.settings.qdrant_url:
                    raise RuntimeError("QDRANT_URL_REQUIRED")
                self.client = AsyncQdrantClient(url=self.settings.qdrant_url, timeout=5)
            elif self.settings.vector_backend == "local":
                # Rebuilt from SQL derivatives, without cross-process file locks.
                self.client = AsyncQdrantClient(location=":memory:")
            else:
                raise RuntimeError("VECTOR_BACKEND_DISABLED")
        async with AsyncSession(self.engine) as s:
            if self.settings.feature("vector_sync_cache"):
                versions = dict(
                    (
                        await s.execute(
                            select(SemanticVector.id, SemanticVector.revision).where(
                                SemanticVector.collection == collection,
                                SemanticVector.revision.like(self.encoder_id + ":%"),
                            )
                        )
                    ).all()
                )
                known = self.collection_revisions.get(collection, {})
                if self.client and versions and versions == known:
                    count("vector_sync_reused")
                    return True
                changed = [
                    identity
                    for identity, revision in versions.items()
                    if known.get(identity) != revision
                ]
                rows = (
                    (
                        await s.scalars(
                            select(SemanticVector).where(SemanticVector.id.in_(changed))
                        )
                    ).all()
                    if changed
                    else []
                )
                removed = set(known) - versions.keys()
                if (
                    removed
                    and self.client
                    and await self.client.collection_exists(self.collection_name(collection))
                ):
                    await self.client.delete(
                        self.collection_name(collection),
                        points_selector=[self.point_id(identity) for identity in removed],
                    )
                if not rows:
                    self.collection_revisions[collection] = versions
                    return bool(versions)
            else:
                rows = (
                    await s.scalars(
                        select(SemanticVector).where(
                            SemanticVector.collection == collection,
                            SemanticVector.revision.like(self.encoder_id + ":%"),
                        )
                    )
                ).all()
        if not rows:
            return False
        name = self.collection_name(collection)
        if not await self.client.collection_exists(name):
            await self.client.create_collection(
                name,
                vectors_config=models.VectorParams(
                    size=len(rows[0].vector), distance=models.Distance.COSINE
                ),
            )
        points = []
        for row in rows:
            if self.revisions.get(row.id) != row.revision:
                points.append(
                    models.PointStruct(
                        id=self.point_id(row.id),
                        vector=row.vector,
                        payload={**row.payload, "identity": row.id, "revision": row.revision},
                    )
                )
        if points:
            await self.client.upsert(name, points, wait=True)
        self.revisions.update({v.id: v.revision for v in rows})
        if self.settings.feature("vector_sync_cache"):
            self.collection_revisions[collection] = versions
        return True

    async def search(self, collection, query, filters=None, limit=20, cache_scope=None):
        async with self.lock:
            if not await self._sync(collection):
                return []
            vector = (
                await self.embed([query], scope=(filters or {}).get("user_id") or cache_scope)
            )[0]
            conditions = [
                models.FieldCondition(key=k, match=models.MatchValue(value=v))
                for k, v in (filters or {}).items()
            ]
            result = await self.client.query_points(
                self.collection_name(collection),
                query=vector,
                query_filter=models.Filter(must=conditions) if conditions else None,
                limit=limit,
            )
            return [
                {
                    "id": p.payload["identity"],
                    "revision": p.payload.get("source_revision", p.payload["revision"]),
                    "score": p.score,
                }
                for p in result.points
            ]

    async def close(self):
        await self.embedding_cache.close()
        if self.client:
            await self.client.close()
