import asyncio
import hashlib
import json
import random
import time
from uuid import uuid4

from fastapi import HTTPException
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.control import check_active
from backend.app.agent.performance import count, measured
from backend.app.agent.writes import preview
from backend.app.db.agent import Approval, ToolInvocation
from backend.app.db.business import User
from backend.app.domain import service


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


class Executor:
    """Governance around framework tools; operation IDs survive graph replay."""

    def __init__(self, engine, registry, run_id, user_id, fence, emit, fault=None):
        self.engine, self.registry, self.run_id, self.user_id = engine, registry, run_id, user_id
        self.fence, self.emit, self.fault = fence, emit, fault
        self.read_slots = asyncio.Semaphore(4)

    def schemas(self):
        return self.registry.schemas()

    def read_only(self, call):
        tool = self.registry.tools.get(call["function"]["name"])
        return tool is None or tool.read_only

    @measured("tool")
    async def execute_call(self, call):
        count("tool_dispatches")
        if self.fault:
            await self.fault("before_tool", call["id"])
        name, raw = call["function"]["name"], call["function"]["arguments"]
        tool = self.registry.tools.get(name)
        if tool is None:
            return {"ok": False, "code": "TOOL_NOT_ALLOWED"}
        try:
            args = tool.args_model.model_validate_json(raw)
            canonical = args.model_dump(mode="json")
        except (ValueError, TypeError, ValidationError):
            return {"ok": False, "code": "INVALID_TOOL_ARGUMENTS"}
        args_hash = digest(canonical)
        async with service.transaction(self.engine) as s:
            fenced_run = await self.fence(s)
            check_active(fenced_run)
            user = await s.get(User, self.user_id)
            if user is None or user.role not in tool.required_roles:
                return {"ok": False, "code": "PERMISSION_DENIED"}
            from backend.app.agent.constraint_guard import check_constraints

            violation = await check_constraints(s, self.run_id, name, args)
            if violation:
                from backend.app.db.agent import RunEvent

                fenced_run.next_event_seq += 1
                s.add(
                    RunEvent(
                        run_id=self.run_id,
                        seq=fenced_run.next_event_seq,
                        type="tool_blocked",
                        payload={"name": name, "arguments": canonical, "result": violation},
                    )
                )
                return violation
            value = (
                await s.scalars(
                    select(ToolInvocation).where(
                        ToolInvocation.run_id == self.run_id,
                        ToolInvocation.tool_call_id == call["id"],
                    )
                )
            ).one_or_none()
            if value is None:
                value = ToolInvocation(
                    id=uuid4().hex,
                    run_id=self.run_id,
                    user_id=self.user_id,
                    tool_call_id=call["id"],
                    name=name,
                    version=tool.version,
                    args=canonical,
                    args_hash=args_hash,
                    read_only=tool.read_only,
                    status="prepared",
                )
                s.add(value)
                await s.flush()
            if value.name != name or value.args_hash != args_hash or value.version != tool.version:
                service.fail("INVOCATION_BINDING_MISMATCH")
            if value.result is not None:
                return value.result
            operation_id = value.id
            if not tool.read_only and await s.get(Approval, operation_id) is None:
                try:
                    snapshot = await preview(s, self.user_id, name, args)
                except HTTPException as exc:
                    value.result = {"ok": False, "code": exc.detail["code"]}
                    value.status = "failed"
                    return value.result
                s.add(
                    Approval(
                        id=operation_id,
                        run_id=self.run_id,
                        user_id=self.user_id,
                        args_hash=digest({"args": canonical, "snapshot": snapshot}),
                        snapshot=snapshot,
                        status="pending",
                        expires_at=time.time() + 600,
                    )
                )
        if not tool.read_only:
            # Exactly one dynamic interrupt per node execution. No effects before approval.
            interrupt({"approval_id": operation_id, "tool": name})
            async with service.transaction(self.engine) as s:
                check_active(await self.fence(s))
                approval = await s.get(Approval, operation_id)
                if approval.status != "executed" and approval.expires_at <= time.time():
                    approval.status = "expired"
        await self.emit(
            "tool_started", {"name": name, "arguments": canonical, "operation_id": operation_id}
        )
        if tool.read_only:
            result = await self.read(tool, args)
        else:

            async def handler(s):
                check_active(await self.fence(s))
                approval = (
                    await s.scalars(
                        select(Approval).where(Approval.id == operation_id).with_for_update()
                    )
                ).one()
                if approval.status != "approved" or approval.expires_at <= time.time():
                    service.fail("APPROVAL_EXPIRED_OR_NOT_APPROVED", 403)
                current = await preview(s, self.user_id, name, args)
                if approval.args_hash != digest({"args": canonical, "snapshot": current}):
                    service.fail("APPROVED_BUSINESS_STATE_CHANGED")
                result = await tool.handler(s, self.user_id, args)
                approval.status = "executed"
                return result

            try:
                async with asyncio.timeout(tool.timeout_seconds):
                    value = await service.mutate(
                        self.engine, self.user_id, name, operation_id, canonical, handler
                    )
                if self.fault:
                    await self.fault("after_business_commit", operation_id)
                result = {
                    "ok": True,
                    "data": value,
                    "execution_state": "committed",
                    "approval_status": "executed",
                    "operation_id": operation_id,
                }
            except HTTPException as exc:
                result = {"ok": False, "code": exc.detail["code"]}
            except TimeoutError:
                # Query the idempotency record before considering any unknown write outcome.
                from backend.app.db.business import IdempotencyRecord

                async with AsyncSession(self.engine) as s:
                    known = (
                        await s.scalars(
                            select(IdempotencyRecord).where(
                                IdempotencyRecord.user_id == self.user_id,
                                IdempotencyRecord.kind == name,
                                IdempotencyRecord.request_key == operation_id,
                            )
                        )
                    ).one_or_none()
                    result = (
                        {
                            "ok": True,
                            "data": known.result,
                            "execution_state": "committed",
                            "approval_status": "executed",
                            "operation_id": operation_id,
                        }
                        if known
                        else {"ok": False, "code": "UNKNOWN_WRITE_OUTCOME"}
                    )
        if len(json.dumps(result, ensure_ascii=False).encode()) > 16384:
            result = {"ok": False, "code": "TOOL_RESULT_TOO_LARGE"}
        async with service.transaction(self.engine) as s:
            await self.fence(s)
            value = await s.get(ToolInvocation, operation_id)
            value.result, value.status = result, "succeeded" if result["ok"] else "failed"
        await self.emit(
            "tool_finished", {"name": name, "operation_id": operation_id, "result": result}
        )
        return result

    async def read(self, tool, args):
        async with self.read_slots:
            for attempt in range(tool.max_retries + 1):
                count("tool_attempts")
                if attempt:
                    count("tool_retries")
                try:
                    async with asyncio.timeout(tool.timeout_seconds):
                        return {"ok": True, "data": await tool.handler(args)}
                except TimeoutError:
                    if attempt == tool.max_retries:
                        return {"ok": False, "code": "TOOL_TIMEOUT"}
                    await asyncio.sleep(0.05 * 2**attempt + random.uniform(0, 0.025))
                except HTTPException as exc:
                    return {"ok": False, "code": exc.detail["code"]}
                except Exception:
                    return {"ok": False, "code": "PERMANENT_TOOL_FAILURE"}
