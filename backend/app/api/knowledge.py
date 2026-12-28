import asyncio
import json
import time
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.business import Body, Confirm, CurrentUser
from backend.app.core.settings import ROOT
from backend.app.db.agent import AgentRun
from backend.app.db.knowledge import KnowledgeChunk, MemoryFact, RunContext
from backend.app.domain import service

router = APIRouter(prefix="/api")


class MemoryCreate(Confirm):
    key: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=200)
    expected_version: int = Field(default=0, ge=0)
    expires_at: float | None = None

    @field_validator("expires_at")
    @classmethod
    def future(cls, value):
        if value is not None and not time.time() < value < time.time() + 365 * 86400:
            raise ValueError("Expiry must be in the next year")
        return value


class MemoryEdit(Confirm):
    value: str = Field(min_length=1, max_length=200)
    expected_version: int = Field(ge=1)


class MemoryDelete(Confirm):
    expected_version: int = Field(ge=1)


@router.get("/memories")
async def memories(request: Request, user: CurrentUser, include_deleted: bool = False):
    return {
        "items": await request.app.state.memory.list(user["id"], include_deleted),
        "retention": "删除偏好会失效后续召回；原始聊天和业务审计独立保留，不宣称彻底遗忘",
    }


@router.post("/memories")
async def create(body: MemoryCreate, request: Request, user: CurrentUser):
    return await request.app.state.memory.change(
        user["id"], body.key, body.value, expected=body.expected_version, expires=body.expires_at
    )


@router.post("/memories/reindex")
async def reindex(body: Confirm, request: Request, user: CurrentUser):
    return await request.app.state.memory.reindex(user["id"])


@router.patch("/memories/{memory_id}")
async def edit(memory_id: str, body: MemoryEdit, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        row = await service.owned(s, MemoryFact, memory_id, user["id"])
        key = row.key
    return await request.app.state.memory.change(
        user["id"], key, body.value, expected=body.expected_version
    )


@router.delete("/memories/{memory_id}")
async def remove(memory_id: str, body: MemoryDelete, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        row = await service.owned(s, MemoryFact, memory_id, user["id"])
        key = row.key
    return await request.app.state.memory.change(
        user["id"], key, expected=body.expected_version, deleting=True
    )


@router.get("/memories/recall/search")
async def recall(
    request: Request, user: CurrentUser, query: str = Query(min_length=1, max_length=500)
):
    return await request.app.state.memory.recall(user["id"], query)


class Search(Body):
    query: str = Field(min_length=1, max_length=500)
    mode: Literal["bm25", "dense", "hybrid"] = "hybrid"
    top_k: int = Field(default=5, ge=1, le=10)


@router.post("/knowledge/search")
async def search(body: Search, request: Request, user: CurrentUser):
    return await request.app.state.knowledge.search(
        body.query, body.mode, body.top_k, permission_scope=user["id"]
    )


@router.get("/knowledge/manifest")
async def manifest(request: Request):
    return {"items": await request.app.state.knowledge.public_manifest(), "simulated": True}


@router.get("/knowledge/chunks/{chunk_id}")
async def chunk(chunk_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        row = await s.get(KnowledgeChunk, chunk_id)
        if row is None or row.status != "active":
            service.fail("KNOWLEDGE_CHUNK_NOT_FOUND", 404)
        return service.public(row)


@router.get("/runs/{run_id}/context")
async def context(run_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        await service.owned(s, AgentRun, run_id, user["id"])
        row = await s.get(RunContext, run_id)
        if row is None:
            return {"manifest": None}
        from backend.app.db.agent import ToolInvocation

        citations = list(row.manifest.get("citations", []))
        calls = (
            await s.scalars(
                select(ToolInvocation).where(
                    ToolInvocation.run_id == run_id,
                    ToolInvocation.name == "search_knowledge",
                    ToolInvocation.status == "succeeded",
                )
            )
        ).all()
        for call in calls:
            citations.extend(
                v["citation"] for v in (call.result or {}).get("data", {}).get("items", [])
            )
        return {"manifest": {**row.manifest, "citations": list(dict.fromkeys(citations))}}


@router.get("/evaluations")
async def evaluations(user: CurrentUser):
    def read():
        items = []
        for path in sorted((ROOT / "evals/reports").glob("benchmark_*.json"), reverse=True):
            if path.name == "benchmark_latest.json":
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if "summary" in record:
                items.append(
                    {
                        "id": path.stem,
                        **{
                            k: v
                            for k, v in record.items()
                            if k
                            in {
                                "timestamp",
                                "model",
                                "configuration",
                                "summary",
                                "limits",
                                "split",
                                "tag",
                            }
                        },
                    }
                )
        preferred = (
            "benchmark_full"
            if any(v["id"] == "benchmark_full" for v in items)
            else items[0]["id"]
            if items
            else None
        )
        return {"items": items, "preferred": preferred}

    return await asyncio.to_thread(read)
