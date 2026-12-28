import re
import time
from uuid import uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.agent import AgentRun, ChatMessage
from backend.app.db.business import User
from backend.app.db.knowledge import (
    IndexJob,
    MemoryCandidate,
    MemoryFact,
    MemoryState,
    RunContext,
    SessionSummary,
)
from backend.app.domain import service

KEYS = {"connector_type", "budget_yuan", "usual_time", "preferred_station", "price_priority"}


def validate_value(key, value):
    if key not in KEYS:
        service.fail("MEMORY_KEY_NOT_ALLOWED", 422)
    value = str(value).strip()
    valid = {
        "connector_type": value in {"ac", "dc"},
        "budget_yuan": bool(re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", value))
        and 0 < float(value) <= 1000,
        "usual_time": bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)),
        "preferred_station": bool(re.fullmatch(r"(?:sim-station-\d{2}|public-ST_\d{6})", value)),
        "price_priority": value in {"cost", "speed", "distance"},
    }
    if not valid[key]:
        service.fail("INVALID_MEMORY_VALUE", 422)
    return value


def extract_explicit(text):
    """Conservative rule extraction of explicit user commands, never tool/assistant text."""
    text = text.strip()
    if re.search(r"是否|如何|怎么|怎样|为什么|能否|吗|[？?]|如果|假设|举例", text):
        return []  # Discussing or hypothesizing a command does not authorize persistence.
    deleting = bool(re.match(r"^(请)?(忘记|删除|清除)", text))
    writing = bool(re.match(r"^(请)?(记住|保存我的|把我的.{0,20}改为|将我的.{0,20}改为)", text))
    if not deleting and not writing:
        return []
    if deleting and re.fullmatch(
        r"(?:请)?(?:忘记|删除|清除)(?:我的)?(?:全部|所有)?(?:充电偏好|偏好|长期记忆)[。！!]?",
        text,
    ):
        return [(key, "DELETE", None) for key in sorted(KEYS)]
    from backend.app.knowledge.constraints import analyze_constraints

    parsed = analyze_constraints([], text, [])
    parsed_slots = (
        parsed["slots"] if parsed["status"] not in {"unsatisfiable", "needs_clarification"} else {}
    )
    found = []
    if any(w in text for w in ("充电类型", "快充", "慢充", "connector_type")):
        found.append(("connector_type", parsed_slots.get("connector_type", {}).get("value")))
    if "预算" in text or "budget_yuan" in text:
        found.append(("budget_yuan", parsed_slots.get("budget_yuan", {}).get("value")))
    if "常用时间" in text or "usual_time" in text:
        match = re.search(r"([012]?\d):([0-5]\d)", text)
        found.append(("usual_time", f"{int(match[1]):02}:{match[2]}" if match else None))
    if "常用站" in text or "preferred_station" in text:
        match = re.search(r"(?:sim-station-\d{2}|public-ST_\d{6})", text)
        found.append(("preferred_station", match[0] if match else None))
    if "排序偏好" in text or "price_priority" in text:
        value = next(
            (
                v
                for word, v in [("价格", "cost"), ("速度", "speed"), ("距离", "distance")]
                if word in text
            ),
            None,
        )
        found.append(("price_priority", value))
    if not found:
        return [("unsupported", "NOOP", None)]
    return [
        (key, "DELETE" if deleting else "UPSERT" if value else "NOOP", value)
        for key, value in found
    ]


class MemoryService:
    def __init__(self, engine, vectors, cache=None):
        self.engine, self.vectors, self.cache = engine, vectors, cache

    @staticmethod
    async def state(s, user_id):
        value = await s.get(MemoryState, user_id)
        if value is None:
            value = MemoryState(user_id=user_id, epoch=0, history_cutoff=0)
            s.add(value)
            await s.flush()
        return value

    async def _change(
        self, s, user_id, key, value, expected, source, source_type, expires, deleting=False
    ):
        if key not in KEYS:
            service.fail("MEMORY_KEY_NOT_ALLOWED", 422)
        row = (
            await s.scalars(
                select(MemoryFact)
                .where(
                    MemoryFact.user_id == user_id,
                    MemoryFact.scope == "charging",
                    MemoryFact.key == key,
                )
                .with_for_update()
            )
        ).one_or_none()
        version = row.version if row else 0
        if expected is not None and expected != version:
            service.fail("MEMORY_VERSION_CONFLICT")
        if not deleting:
            value = validate_value(key, value)
        if row and (
            (deleting and row.status == "deleted")
            or (
                not deleting
                and row.status == "active"
                and row.value == value
                and row.expires_at == expires
            )
        ):
            return row, "NOOP"
        action = "DELETE" if deleting else "UPDATE" if row else "ADD"
        if row is None:
            row = MemoryFact(
                id=uuid4().hex,
                user_id=user_id,
                scope="charging",
                key=key,
                version=0,
                source_type=source_type,
                updated_at=time.time(),
                status="active",
            )
            s.add(row)
        row.version += 1
        row.status, row.value = ("deleted", None) if deleting else ("active", value)
        row.source_message_id, row.source_type = source, source_type
        row.expires_at, row.updated_at = expires, time.time()
        state = await self.state(s, user_id)
        state.epoch += 1
        # Conservative privacy boundary: older raw turns/summaries cannot resurrect old preferences.
        state.history_cutoff = time.time()
        await s.execute(delete(SessionSummary).where(SessionSummary.user_id == user_id))
        if deleting:
            await s.execute(
                update(MemoryCandidate)
                .where(MemoryCandidate.user_id == user_id, MemoryCandidate.key == key)
                .values(value=None, status="redacted_after_delete")
            )
        stale = select(RunContext.run_id).where(
            RunContext.user_id == user_id, RunContext.memory_epoch < state.epoch
        )
        await s.execute(
            update(AgentRun)
            .where(
                AgentRun.id.in_(stale),
                AgentRun.status.in_(["created", "running", "paused", "waiting_approval"]),
            )
            .values(cancel_requested=True, error_code="MEMORY_CONTEXT_INVALIDATED")
        )
        if deleting:
            from backend.app.db.knowledge import SemanticVector

            await s.execute(delete(SemanticVector).where(SemanticVector.id == row.id))
        s.add(
            IndexJob(
                id=uuid4().hex,
                user_id=user_id,
                memory_id=row.id,
                version=row.version,
                status="pending",
                attempts=0,
            )
        )
        await s.flush()
        return row, action

    async def change(
        self,
        user_id,
        key,
        value=None,
        expected=None,
        source=None,
        source_type="confirmed_ui",
        expires=None,
        deleting=False,
    ):
        async with service.transaction(self.engine) as s:
            await s.execute(select(User.id).where(User.id == user_id).with_for_update())
            row, action = await self._change(
                s, user_id, key, value, expected, source, source_type, expires, deleting
            )
            result = {"memory": service.public(row), "action": action}
        if self.cache:
            await self.cache.invalidate(user_id)
        return result

    async def ingest(self, user_id, message_id):
        results = []
        async with service.transaction(self.engine) as s:
            await s.execute(select(User.id).where(User.id == user_id).with_for_update())
            message = await s.get(ChatMessage, message_id)
            from backend.app.db.agent import Conversation

            if message is None or message.role != "user":
                service.fail("INVALID_MEMORY_SOURCE", 422)
            await service.owned(s, Conversation, message.conversation_id, user_id)
            for key, action, value in extract_explicit(message.content):
                existing = (
                    await s.scalars(
                        select(MemoryCandidate).where(
                            MemoryCandidate.source_message_id == message.id,
                            MemoryCandidate.key == key,
                        )
                    )
                ).one_or_none()
                if existing:
                    results.append(
                        {"key": key, "action": existing.action, "status": existing.status}
                    )
                    continue
                status = "confirmed_explicit" if action != "NOOP" else "needs_clarification"
                if action != "NOOP":
                    # Unknown/ambiguous values never become authoritative memories.
                    try:
                        if action != "DELETE":
                            value = validate_value(key, value)
                    except Exception:
                        action, status, value = "NOOP", "rejected_invalid_value", None
                if action != "NOOP":
                    _, action = await self._change(
                        s,
                        user_id,
                        key,
                        value,
                        None,
                        message.id,
                        "explicit_user_message",
                        None,
                        deleting=action == "DELETE",
                    )
                s.add(
                    MemoryCandidate(
                        id=uuid4().hex,
                        user_id=user_id,
                        source_message_id=message.id,
                        key=key,
                        action=action,
                        value=value if action not in {"DELETE", "NOOP"} else None,
                        status=status,
                    )
                )
                results.append({"key": key, "action": action, "status": status})
        if results and self.cache:
            await self.cache.invalidate(user_id)
        return results

    async def list(self, user_id, include_deleted=False):
        async with AsyncSession(self.engine) as s:
            query = select(MemoryFact).where(MemoryFact.user_id == user_id)
            if not include_deleted:
                query = query.where(
                    MemoryFact.status == "active",
                    (MemoryFact.expires_at.is_(None)) | (MemoryFact.expires_at > time.time()),
                )
            return [
                service.public(v) for v in (await s.scalars(query.order_by(MemoryFact.key))).all()
            ]

    async def drain(self, user_id, limit=10):
        async with AsyncSession(self.engine) as s:
            ids = (
                await s.scalars(
                    select(IndexJob.id)
                    .where(
                        IndexJob.user_id == user_id,
                        IndexJob.status == "pending",
                        IndexJob.attempts < 3,
                    )
                    .limit(limit)
                )
            ).all()
        for identity in ids:
            async with AsyncSession(self.engine) as s:
                job = await s.get(IndexJob, identity)
                row = await s.get(MemoryFact, job.memory_id)
                fact = service.public(row)
            try:
                if fact["status"] != "active" or (
                    fact["expires_at"] and fact["expires_at"] <= time.time()
                ):
                    await self.vectors.remove(fact["id"])
                else:
                    await self.vectors.put(
                        fact["id"],
                        "memory",
                        str(fact["version"]),
                        f"用户充电偏好 {fact['key']} {fact['value']}",
                        {"user_id": user_id, "scope": "charging", "version": fact["version"]},
                    )
                error = None
            except Exception as exc:
                error = type(exc).__name__
            async with service.transaction(self.engine) as s:
                job = await s.get(IndexJob, identity)
                job.attempts += 1
                job.status, job.error_code = (
                    ("done", None)
                    if error is None
                    else ("failed" if job.attempts >= 3 else "pending", error)
                )

    async def reindex(self, user_id):
        added = 0
        async with service.transaction(self.engine) as s:
            await s.execute(select(User.id).where(User.id == user_id).with_for_update())
            facts = (
                await s.scalars(
                    select(MemoryFact).where(
                        MemoryFact.user_id == user_id,
                        MemoryFact.status == "active",
                        (MemoryFact.expires_at.is_(None)) | (MemoryFact.expires_at > time.time()),
                    )
                )
            ).all()
            for fact in facts:
                pending = (
                    await s.scalars(
                        select(IndexJob.id).where(
                            IndexJob.memory_id == fact.id,
                            IndexJob.version == fact.version,
                            IndexJob.status == "pending",
                        )
                    )
                ).first()
                if not pending:
                    s.add(
                        IndexJob(
                            id=uuid4().hex,
                            user_id=user_id,
                            memory_id=fact.id,
                            version=fact.version,
                            status="pending",
                            attempts=0,
                        )
                    )
                    added += 1
        return {"scheduled": added, "note": "索引是派生数据，召回仍检查SQL当前版本"}

    async def recall(self, user_id, query):
        encoder_id = getattr(self.vectors, "encoder_id", None)
        if encoder_id:
            from backend.app.db.knowledge import SemanticVector

            async with service.transaction(self.engine) as s:
                facts = (
                    await s.scalars(
                        select(MemoryFact).where(
                            MemoryFact.user_id == user_id,
                            MemoryFact.status == "active",
                            (MemoryFact.expires_at.is_(None))
                            | (MemoryFact.expires_at > time.time()),
                        )
                    )
                ).all()
                for fact in facts:
                    vector = await s.get(SemanticVector, fact.id)
                    pending = (
                        await s.scalars(
                            select(IndexJob.id).where(
                                IndexJob.memory_id == fact.id,
                                IndexJob.version == fact.version,
                                IndexJob.status.in_(["pending", "failed"]),
                            )
                        )
                    ).first()
                    if not pending and (
                        vector is None or not vector.revision.startswith(encoder_id + ":")
                    ):
                        s.add(
                            IndexJob(
                                id=uuid4().hex,
                                user_id=user_id,
                                memory_id=fact.id,
                                version=fact.version,
                                status="pending",
                                attempts=0,
                            )
                        )
        await self.drain(user_id)
        try:
            candidates = await self.vectors.search(
                "memory", query, {"user_id": user_id, "scope": "charging"}, limit=8
            )
            authoritative = await self.list(user_id)
            by_id = {v["id"]: v for v in authoritative}
            semantic = [
                by_id[c["id"]]
                for c in candidates
                if c["id"] in by_id and str(by_id[c["id"]]["version"]) == c["revision"]
            ]
            index_status = "qdrant_" + self.vectors.settings.vector_backend
        except Exception as exc:
            semantic, index_status = [], type(exc).__name__
            authoritative = await self.list(user_id)
        # Whitelisted structured preferences are exact facts, independent of vector availability.
        merged = {v["id"]: v for v in [*semantic, *authoritative]}
        return {
            "items": list(merged.values())[:5],
            "semantic_validated_ids": [v["id"] for v in semantic],
            "index_status": index_status,
            "authority": "sql_active_version_expiry_checked",
        }
