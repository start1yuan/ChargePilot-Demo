import asyncio
import hashlib
import re
from pathlib import Path
from threading import Lock

import jieba
import yaml
from rank_bm25 import BM25Okapi
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.performance import count, current, measured
from backend.app.core.bounded_cache import BoundedCache, CacheUnavailable
from backend.app.core.settings import ROOT
from backend.app.db.knowledge import KnowledgeChunk, SemanticVector
from backend.app.domain import service

_tokenizer = jieba.Tokenizer()
_tokenizer.tmp_dir = str(ROOT / ".cache")
_tokenizer.cache_file = "jieba_chargepilot.cache"
_tokenizer_lock = Lock()


def tokens(text):
    return [w.lower() for w in _tokenizer.cut(text) if re.search(r"[\w\u4e00-\u9fff]", w)]


def tokenize_corpus(chunks, query):
    with _tokenizer_lock:
        return [tokens(c["title"] + " " + c["content"]) for c in chunks], tokens(query)


def parse_markdown(path):
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError("KNOWLEDGE_METADATA_REQUIRED")
    _, front, body = text.split("---", 2)
    metadata = yaml.safe_load(front)
    if not metadata.get("simulated"):
        raise ValueError("THIS_CORPUS_REQUIRES_SIMULATED_LABEL")
    required = ["id", "title", "version", "scope", "effective_at", "license"]
    if any(not metadata.get(k) for k in required):
        raise ValueError("KNOWLEDGE_METADATA_REQUIRED")
    chunks = []
    section = metadata["title"]
    # Section boundaries are retained; long sections have bounded character chunks/overlap.
    for part in re.split(r"(?m)^## ", body):
        if not part.strip():
            continue
        lines = part.strip().splitlines()
        if len(lines) > 1 and not lines[0].startswith("#"):
            section = lines[0]
        content = "\n".join(lines).strip()
        if content.startswith("# ") and len(content) < 100:
            continue
        for start in range(0, len(content), 620):
            piece = content[start : start + 700]
            identity = f"{metadata['id']}:{len(chunks) + 1}"
            chunks.append(
                {
                    "id": identity,
                    "document_id": metadata["id"],
                    "title": metadata["title"],
                    "section": section,
                    "version": str(metadata["version"]),
                    "scope": metadata["scope"],
                    "content": piece,
                    "content_hash": hashlib.sha256(piece.encode()).hexdigest(),
                    "metadata_json": {
                        **metadata,
                        "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                    },
                    "status": "active",
                }
            )
    return chunks


class Knowledge:
    def __init__(self, engine, vectors, settings):
        self.engine, self.vectors, self.settings = engine, vectors, settings
        self.retrieval_cache = BoundedCache(
            "retrieval_cache",
            settings.harness_cache_entries,
            settings.harness_cache_bytes,
            settings.harness_cache_ttl_seconds,
        )
        self.bm25_cache = BoundedCache(
            "bm25_cache",
            4,
            settings.harness_cache_bytes,
            settings.harness_cache_ttl_seconds,
            clone=lambda value: value,
            sizer=lambda value: value[1],
        )

    async def ingest(self, directory=None):
        directory = await asyncio.to_thread(Path(directory or ROOT / "knowledge/manuals").resolve)
        if not directory.is_relative_to(ROOT):
            raise ValueError("CORPUS_MUST_BE_PROJECT_LOCAL")
        chunks = [c for p in sorted(directory.glob("*.md")) for c in parse_markdown(p)]
        ids = [c["id"] for c in chunks]
        if len(ids) != len(set(ids)):
            raise ValueError("DUPLICATE_CHUNK_ID")
        async with service.transaction(self.engine) as s:
            obsolete = (
                await s.scalars(select(KnowledgeChunk).where(KnowledgeChunk.id.not_in(ids)))
            ).all()
            for row in obsolete:
                row.status = "retired"
                await s.execute(delete(SemanticVector).where(SemanticVector.id == row.id))
            for value in chunks:
                row = await s.get(KnowledgeChunk, value["id"])
                if row is None:
                    s.add(KnowledgeChunk(**value))
                else:
                    for key, v in value.items():
                        setattr(row, key, v)
        indexed = 0
        for chunk in chunks:
            await self.vectors.put(
                chunk["id"],
                "knowledge",
                chunk["content_hash"],
                chunk["title"] + "\n" + chunk["content"],
                {"scope": chunk["scope"], "simulated": True},
            )
            indexed += 1
        self.retrieval_cache.clear()
        self.bm25_cache.clear()
        return {
            "documents": len({c["document_id"] for c in chunks}),
            "chunks": len(chunks),
            "indexed": indexed,
            "embedding_model": self.settings.embedding_cpu_model,
            "vector_backend": self.settings.vector_backend,
        }

    @measured("rag")
    async def search(
        self, query, mode=None, top_k=5, scope=None, diagnostics=False, permission_scope=None
    ):
        count("retrieval_calls")

        async def retrieve():
            return await self.retrieve(
                query,
                mode,
                20 if self.settings.evidence_policy_enabled else top_k,
                scope,
                diagnostics,
                permission_scope,
            )

        if self.settings.feature("rag_timeout"):
            async with asyncio.timeout(self.settings.harness_rag_timeout_seconds):
                result = await retrieve()
        else:
            result = await retrieve()
        if self.settings.evidence_policy_enabled:
            from backend.app.knowledge.evidence import assess

            # Assess all bounded candidates, not merely the first similar passage.
            candidates = result["items"]
            if self.settings.feature("evidence_resolver"):
                from backend.app.knowledge.resolver import resolve_evidence

                judgment = resolve_evidence(query, candidates)
            else:
                judgment = assess(query, candidates)
            result["items"] = candidates[:top_k]
            result.update(
                candidate_found=bool(candidates),
                candidate_count=len(candidates),
                evidence_assessment=judgment,
                evidence_items=judgment["items"],
                answerable=judgment["status"] == "sufficient",
            )
            if self.settings.feature("evidence_resolver"):
                result["candidate_ids"] = [v["id"] for v in candidates]
        return result

    async def retrieve(
        self, query, mode=None, top_k=5, scope=None, diagnostics=False, permission_scope=None
    ):
        mode = mode or self.settings.rag_retrieval_mode
        if re.search(
            r"政府.{0,10}(补贴|补助)|退税|股票|天气|降雨|卫星|电影|票房|真实银行授信分数|真实充电站.{0,10}空闲|实际银行授信",
            query,
        ):
            return {
                "items": [],
                "answerable": False,
                "reason": "OUTSIDE_SIMULATED_CORPUS",
                "mode": mode,
                "dense_error": None,
                "simulated": True,
            }
        async with AsyncSession(self.engine) as s:
            statement = select(KnowledgeChunk).where(KnowledgeChunk.status == "active")
            if scope:
                statement = statement.where(KnowledgeChunk.scope == scope)
            rows = (await s.scalars(statement.order_by(KnowledgeChunk.id))).all()
            chunks = {v.id: service.public(v) for v in rows}
        if not chunks:
            return {
                "items": [],
                "answerable": False,
                "reason": "KNOWLEDGE_NOT_INDEXED",
                "mode": mode,
            }
        # Re-read current SQL content/status/version before any hit. Tampering without
        # updating content_hash also changes this signature and cannot revive a source.
        signature = hashlib.sha256(
            "|".join(
                c["id"]
                + c["version"]
                + c["content_hash"]
                + c["scope"]
                + hashlib.sha256(c["content"].encode()).hexdigest()
                for c in chunks.values()
            ).encode()
        ).hexdigest()
        perf = current.get()
        permission_scope = (
            permission_scope
            or (getattr(perf, "user_scope", None) if perf else None)
            or "public_manuals"
        )
        key = hashlib.sha256(
            repr(
                (
                    query,
                    mode,
                    top_k,
                    scope,
                    diagnostics,
                    signature,
                    permission_scope,
                    self.vectors.encoder_id,
                    "rrf60:.7:.68",
                )
            ).encode()
        ).hexdigest()

        async def load():
            return await self.rank(
                chunks, query, mode, top_k, scope, diagnostics, signature, permission_scope
            )

        if self.settings.feature("retrieval_cache"):
            try:
                return await self.retrieval_cache.get_or_load(key, load)
            except CacheUnavailable:
                count("retrieval_cache.fallbacks")
        return await load()

    async def rank(
        self, chunks, query, mode, top_k, scope, diagnostics, signature, permission_scope
    ):
        async def build_index():
            count("bm25_builds")
            lex_tokens, _ = await asyncio.to_thread(tokenize_corpus, list(chunks.values()), "")
            return BM25Okapi(lex_tokens), sum(
                len(c["content"].encode()) * 8 + 1000 for c in chunks.values()
            )

        async def lexical_rank():
            if self.settings.feature("bm25_cache"):
                try:
                    index, _ = await self.bm25_cache.get_or_load(signature, build_index)
                except CacheUnavailable:
                    count("bm25_cache.fallbacks")
                    index, _ = await build_index()
            else:
                index, _ = await build_index()
            _, query_tokens = await asyncio.to_thread(tokenize_corpus, [], query)
            return index.get_scores(query_tokens)

        async def vector_rank():
            if mode == "bm25":
                return [], None
            try:
                return await self.vectors.search(
                    "knowledge",
                    query,
                    {"scope": scope} if scope else None,
                    limit=20,
                    **(
                        {"cache_scope": permission_scope}
                        if self.settings.feature("embedding_cache")
                        else {}
                    ),
                ), None
            except Exception as exc:
                return [], type(exc).__name__

        if self.settings.feature("bm25_cache"):
            lexical, vector_result = await asyncio.gather(lexical_rank(), vector_rank())
        else:
            lexical, vector_result = await lexical_rank(), await vector_rank()
        lexical_scores = {
            identity: float(score) for identity, score in zip(chunks, lexical, strict=True)
        }
        bm25 = [
            i
            for i in sorted(chunks, key=lambda k: (-lexical_scores[k], k))
            if lexical_scores[i] > 0
        ][:20]
        dense, dense_scores, dense_error, rejected_versions = [], {}, None, []
        if mode != "bm25":
            hits, dense_error = vector_result
            if not dense_error:
                for hit in hits:
                    if hit["id"] in chunks and hit["revision"] == chunks[hit["id"]]["content_hash"]:
                        dense.append(hit["id"])
                        dense_scores[hit["id"]] = hit["score"]
                    else:
                        rejected_versions.append(hit["id"])
        ranking = bm25 if mode == "bm25" else dense if mode == "dense" else []
        rrf = {}
        if mode == "hybrid":
            for source in [bm25, dense]:
                for rank, identity in enumerate(source, 1):
                    rrf[identity] = rrf.get(identity, 0) + 1 / (60 + rank)
            ranking = sorted(rrf, key=lambda k: (-rrf[k], k))
        # A conservative abstention gate, calibrated only on the development split.
        useful = [
            i for i in ranking if lexical_scores.get(i, 0) >= 0.7 or dense_scores.get(i, 0) >= 0.68
        ]
        results = []
        for identity in useful[:top_k]:
            c = chunks[identity]
            results.append(
                {
                    **c,
                    "citation": f"[{c['id']}@{c['version']}]",
                    "scores": {
                        "bm25": lexical_scores.get(identity, 0),
                        "dense": dense_scores.get(identity),
                        "rrf": rrf.get(identity),
                    },
                }
            )
        result = {
            "items": results,
            "answerable": bool(results),
            "mode": mode,
            "dense_error": dense_error,
            "reranker": "not_configured_rrf_used",
            "simulated": True,
        }
        if diagnostics:
            result["diagnostics"] = {
                "bm25_candidates": bm25,
                "dense_candidates": dense,
                "ranking": ranking,
                "version_filtered": rejected_versions,
                "confidence_passed": useful,
            }
        return result

    async def close(self):
        await self.retrieval_cache.close()
        await self.bm25_cache.close()

    async def public_manifest(self):
        async with AsyncSession(self.engine) as s:
            rows = (
                await s.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.status == "active")
                    .order_by(KnowledgeChunk.id)
                )
            ).all()
            return [
                {
                    "id": v.id,
                    "document_id": v.document_id,
                    "title": v.title,
                    "section": v.section,
                    "version": v.version,
                    "scope": v.scope,
                    "content_hash": v.content_hash,
                    "simulated": True,
                }
                for v in rows
            ]
