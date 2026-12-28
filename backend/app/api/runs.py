import asyncio
import hashlib
import json
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import AliasChoices, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.outcomes import outcome, public_run, receipts
from backend.app.agent.runtime import ACTIVE, TERMINAL
from backend.app.agent.tools import registry
from backend.app.api.business import Body, CurrentUser
from backend.app.db.agent import (
    AgentRun,
    Approval,
    ChatMessage,
    Conversation,
    RunEvent,
    ToolInvocation,
)
from backend.app.db.business import User
from backend.app.domain import service

router = APIRouter(prefix="/api")


class SessionCreate(Body):
    title: str = Field(default="新的充电任务", min_length=1, max_length=100)


class RunCreate(Body):
    session_id: str = Field(
        validation_alias=AliasChoices("session_id", "conversationId"), max_length=64
    )
    message: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(
        validation_alias=AliasChoices("request_id", "requestId"), min_length=8, max_length=100
    )


@router.post("/conversations")
async def create_session(body: SessionCreate, request: Request, user: CurrentUser):
    async with service.transaction(request.app.state.engine) as s:
        value = Conversation(
            id=uuid4().hex, user_id=user["id"], title=body.title, next_message_seq=0
        )
        s.add(value)
        await s.flush()
        return service.public(value)


@router.get("/conversations")
async def sessions(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        values = (
            await s.scalars(
                select(Conversation)
                .where(Conversation.user_id == user["id"])
                .order_by(Conversation.created_at.desc(), Conversation.id)
                .limit(100)
            )
        ).all()
        return {"items": [service.public(v) for v in values]}


@router.get("/conversations/{session_id}/messages")
async def messages(session_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        await service.owned(s, Conversation, session_id, user["id"])
        values = (
            await s.scalars(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == session_id)
                .order_by(ChatMessage.sequence)
                .limit(200)
            )
        ).all()
        return {"items": [service.public(v) for v in values]}


@router.post("/runs")
async def create_run(body: RunCreate, request: Request, user: CurrentUser):
    digest = hashlib.sha256(
        json.dumps({"session": body.session_id, "message": body.message}, sort_keys=True).encode()
    ).hexdigest()
    async with service.transaction(request.app.state.engine) as s:
        await s.execute(select(User.id).where(User.id == user["id"]).with_for_update())
        session = await service.owned(s, Conversation, body.session_id, user["id"], True)
        previous = (
            await s.scalars(
                select(AgentRun).where(
                    AgentRun.user_id == user["id"], AgentRun.request_id == body.request_id
                )
            )
        ).one_or_none()
        if previous:
            if previous.args_hash != digest:
                service.fail("REQUEST_ID_REUSED_WITH_DIFFERENT_ARGUMENTS")
            return {**await public_run(s, previous), "idempotent_replay": True}
        active_count = await s.scalar(
            select(func.count())
            .select_from(AgentRun)
            .where(AgentRun.user_id == user["id"], AgentRun.status.in_(ACTIVE))
        )
        if active_count >= 2:
            service.fail("USER_RUN_LIMIT", 429)
        active = (
            await s.scalars(
                select(AgentRun.id).where(
                    AgentRun.session_id == session.id, AgentRun.status.in_(ACTIVE)
                )
            )
        ).first()
        if active:
            service.fail("SESSION_HAS_ACTIVE_RUN")
        run = AgentRun(
            id=uuid4().hex,
            user_id=user["id"],
            session_id=session.id,
            request_id=body.request_id,
            goal=body.message,
            args_hash=digest,
            status="created",
            cancel_requested=False,
            next_event_seq=0,
            usage={"performance": {"submitted_at_epoch": time.time()}}
            if request.app.state.settings.harness_metrics_enabled
            else {},
        )
        s.add(run)
        session.next_message_seq += 1
        s.add(
            ChatMessage(
                id=uuid4().hex,
                conversation_id=session.id,
                role="user",
                content=body.message,
                sequence=session.next_message_seq,
            )
        )
        await s.flush()
        response = service.public(run)
    request.app.state.agent_runtime.notify()
    return {**response, "idempotent_replay": False}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return await public_run(s, await service.owned(s, AgentRun, run_id, user["id"]))


@router.get("/runs/{run_id}/outcome")
async def run_outcome(run_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return await outcome(s, await service.owned(s, AgentRun, run_id, user["id"]))


@router.get("/operations/{operation_id}")
async def operation(operation_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        item = await service.owned(s, ToolInvocation, operation_id, user["id"])
        values = await receipts(s, user["id"], run_id=item.run_id)
        found = next((v for v in values if v["operation_id"] == operation_id), None)
        if found is None:
            service.fail("WRITE_OPERATION_NOT_FOUND", 404)
        return found


@router.post("/runs/{run_id}/cancel")
async def cancel(run_id: str, request: Request, user: CurrentUser):
    async with service.transaction(request.app.state.engine) as s:
        run = await service.owned(s, AgentRun, run_id, user["id"], True)
        if run.status not in TERMINAL:
            run.cancel_requested = True
            if run.status == "paused":
                run.status = "created"
        response = service.public(run)
    request.app.state.agent_runtime.notify()
    return response


@router.post("/runs/{run_id}/pause")
async def pause(run_id: str, request: Request, user: CurrentUser):
    async with service.transaction(request.app.state.engine) as s:
        run = await service.owned(s, AgentRun, run_id, user["id"], True)
        if run.status in TERMINAL:
            service.fail("RUN_ALREADY_TERMINAL")
        run.pause_requested = True
        if run.status == "waiting_approval":
            run.status = "paused"
        return service.public(run)


@router.post("/runs/{run_id}/resume")
async def resume(run_id: str, request: Request, user: CurrentUser):
    async with service.transaction(request.app.state.engine) as s:
        run = await service.owned(s, AgentRun, run_id, user["id"], True)
        if run.status != "paused":
            service.fail("RUN_NOT_PAUSED")
        run.pause_requested = False
        pending = (
            await s.scalars(
                select(Approval.id).where(
                    Approval.run_id == run.id,
                    Approval.status == "pending",
                    Approval.expires_at > time.time(),
                )
            )
        ).first()
        run.status = "waiting_approval" if pending else "created"
        response = service.public(run)
    request.app.state.agent_runtime.notify()
    return response


@router.get("/conversations/{session_id}/runs")
async def session_runs(session_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        await service.owned(s, Conversation, session_id, user["id"])
        values = (
            await s.scalars(
                select(AgentRun)
                .where(AgentRun.session_id == session_id)
                .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
                .limit(20)
            )
        ).all()
        return {"items": [await public_run(s, v) for v in values]}


@router.get("/runs/{run_id}/approvals")
async def approvals(run_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        await service.owned(s, AgentRun, run_id, user["id"])
        values = (
            await s.scalars(
                select(Approval)
                .where(Approval.run_id == run_id)
                .order_by(Approval.created_at, Approval.id)
            )
        ).all()
        items = []
        for value in values:
            invocation = await s.get(ToolInvocation, value.id)
            items.append(
                {**service.public(value), "tool": invocation.name, "arguments": invocation.args}
            )
        return {"items": items}


class Decision(Body):
    decision: Literal["approve", "reject"]
    args_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: Decision, request: Request, user: CurrentUser):
    async with service.transaction(request.app.state.engine) as s:
        # Lock ordering agrees with worker fencing: Run, then Approval.
        proposal = await service.owned(s, Approval, approval_id, user["id"])
        run = await service.owned(s, AgentRun, proposal.run_id, user["id"], True)
        proposal = await service.owned(s, Approval, approval_id, user["id"], True)
        if proposal.args_hash != body.args_hash:
            service.fail("APPROVAL_ARGUMENT_HASH_MISMATCH")
        target = "approved" if body.decision == "approve" else "rejected"
        if proposal.status == target or (proposal.status == "executed" and target == "approved"):
            return {**service.public(proposal), "idempotent_replay": True}
        if proposal.status != "pending":
            service.fail("APPROVAL_ALREADY_DECIDED")
        if proposal.expires_at <= time.time():
            service.fail("APPROVAL_EXPIRED", 410)
        if run.status in TERMINAL or run.cancel_requested:
            service.fail("RUN_CANNOT_APPROVE")
        proposal.status = target
        if run.status == "waiting_approval":
            run.status = "created"
        request.app.state.agent_runtime.event(
            s,
            run,
            "approval_decided",
            {
                "approval_id": proposal.id,
                "decision": body.decision,
            },
        )
        response = {**service.public(proposal), "idempotent_replay": False}
    request.app.state.agent_runtime.notify()
    return response


@router.get("/tools")
async def tools(request: Request, user: CurrentUser):
    values = registry(
        request.app.state.engine,
        user["id"],
        request.app.state.settings,
        request.app.state.knowledge,
        request.app.state.memory,
    ).tools.values()
    return {
        "items": [
            {
                **t.schema(),
                "version": t.version,
                "read_only": t.read_only,
                "required_roles": t.required_roles,
                "approval_policy": t.approval_policy,
                "max_retries": t.max_retries,
                "timeout_seconds": t.timeout_seconds,
                "concurrency_group": t.concurrency_group,
            }
            for t in values
            if user["role"] in t.required_roles
        ]
    }


@router.get("/runs/{run_id}/trace")
async def trace(run_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        run = await service.owned(s, AgentRun, run_id, user["id"])
        calls = (
            await s.scalars(
                select(ToolInvocation)
                .where(ToolInvocation.run_id == run_id)
                .order_by(ToolInvocation.created_at, ToolInvocation.id)
            )
        ).all()
        return {
            "run": service.public(run),
            "tool_invocations": [service.public(v) for v in calls],
            "event_count": run.next_event_seq,
            "framework": "LangGraph checkpoint/interrupt",
            "harness": "leases, response journal, approvals, operation idempotency, SSE replay",
        }


@router.get("/runs/{run_id}/events")
async def events(
    run_id: str,
    request: Request,
    user: CurrentUser,
    after: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None),
):
    async with AsyncSession(request.app.state.engine) as s:
        await service.owned(s, AgentRun, run_id, user["id"])
    if last_event_id:
        try:
            after = max(after, int(last_event_id))
        except ValueError:
            service.fail("INVALID_EVENT_CURSOR", 422)

    async def stream():
        cursor = after
        while not await request.is_disconnected():
            async with AsyncSession(request.app.state.engine) as s:
                run = await service.owned(s, AgentRun, run_id, user["id"])
                values = (
                    await s.scalars(
                        select(RunEvent)
                        .where(RunEvent.run_id == run_id, RunEvent.seq > cursor)
                        .order_by(RunEvent.seq)
                        .limit(100)
                    )
                ).all()
                payloads = [service.public(v) for v in values]
                done = run.status in TERMINAL or run.status in {"waiting_approval", "paused"}
                latest = run.next_event_seq
            for item in payloads:
                cursor = item["seq"]
                yield (
                    f"id: {cursor}\nevent: {item['type']}\n"
                    f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                )
            if done and cursor >= latest:
                break
            if not payloads:
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.2)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
