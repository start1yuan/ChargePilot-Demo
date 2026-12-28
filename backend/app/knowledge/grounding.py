import re
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.agent import ToolInvocation
from backend.app.db.knowledge import KnowledgeChunk, MemoryFact, RunContext
from experiments.native_loop.budget import BudgetExceeded


class CitationError(BudgetExceeded):
    pass


def normalize_citations(answer):
    return re.sub(r"\[citation:(KB\d{2}:\d+@[^\]]+)\]", r"[\1]", answer)


async def validate_memory_liveness(s, context):
    for identity in set(context.manifest.get("memory_ids", [])) | set(
        context.manifest.get("constraint_memory_ids", [])
    ):
        fact = await s.get(MemoryFact, identity)
        if (
            fact is None
            or fact.user_id != context.user_id
            or fact.status != "active"
            or (fact.expires_at is not None and fact.expires_at <= time.time())
        ):
            raise BudgetExceeded("MEMORY_CONTEXT_EXPIRED_OR_DELETED")


async def validate_citations(engine, run_id, answer, *, require_approved=False):
    answer = normalize_citations(answer)
    for token in re.findall(r"\[(?:citation:)?KB[^\]]+\]", answer):
        if not re.fullmatch(r"\[KB\d{2}:\d+@[^\]]+\]", token):
            raise CitationError("MALFORMED_KNOWLEDGE_CITATION")
    citations = re.findall(r"\[(KB\d{2}:\d+)@([^\]]+)\]", answer)
    if not citations:
        return
    async with AsyncSession(engine) as s:
        context = await s.get(RunContext, run_id)
        allowed = set(context.manifest.get("citations", []) if context else [])
        tools = (
            await s.scalars(
                select(ToolInvocation).where(
                    ToolInvocation.run_id == run_id,
                    ToolInvocation.name == "search_knowledge",
                    ToolInvocation.status == "succeeded",
                )
            )
        ).all()
        for invocation in tools:
            for entry in (invocation.result or {}).get("data", {}).get("items", []):
                allowed.add(entry["citation"])
        for identity, version in citations:
            row = await s.get(KnowledgeChunk, identity)
            if (
                f"[{identity}@{version}]" not in allowed
                or row is None
                or row.status != "active"
                or row.version != version
            ):
                raise CitationError("INVALID_OR_RETIRED_CITATION")
            if require_approved:
                from backend.app.domain.service import public
                from backend.app.knowledge.evidence import approved_chunk, approved_sources

                if not approved_chunk(public(row), approved_sources()):
                    raise CitationError("INVALID_OR_RETIRED_CITATION")
