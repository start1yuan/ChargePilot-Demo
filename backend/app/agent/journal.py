import hashlib
import json
from dataclasses import asdict

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.performance import count, current, span, usage
from backend.app.db.agent import ModelResponse
from backend.app.db.knowledge import MemoryState, RunContext
from backend.app.domain.service import transaction
from backend.app.knowledge.grounding import validate_memory_liveness
from experiments.native_loop.budget import BudgetExceeded, upper_token_estimate
from experiments.native_loop.gateway import Completion


class JournalGateway:
    """Persist model response and cumulative usage before the graph checkpoint commits."""

    def __init__(self, inner, engine, run_id, fence, fault=None, settings=None):
        self.inner, self.engine, self.run_id, self.fence = inner, engine, run_id, fence
        self.fault = fault
        self.ledger = inner.ledger
        self.settings = settings

    async def call(self, method, messages, step, **kwargs):
        async with AsyncSession(self.engine) as s:
            context = await s.get(RunContext, self.run_id)
            if context:
                state = await s.get(MemoryState, context.user_id)
                if context.memory_epoch != (state.epoch if state else 0):
                    raise BudgetExceeded("MEMORY_CONTEXT_INVALIDATED")
                await validate_memory_liveness(s, context)
            with span("journal.lookup"):
                cached = await s.get(ModelResponse, (self.run_id, step))
            if cached:
                count("journal_replays")
                return Completion(**cached.response)
        async with transaction(self.engine) as s:
            run = await self.fence(s)
            run.model_inflight = True
        response = None
        adaptive = None
        if self.settings and self.settings.feature("context_planner"):
            from backend.app.knowledge.planning import context_plan, request_manifest

            goal = next(v["content"] for v in reversed(messages) if v["role"] == "user")
            plan = context_plan(goal, self.settings)
            if method == "complete":
                plan["output_budget"] = min(
                    plan["output_budget"],
                    kwargs.get("max_output") or self.settings.llm_max_output_tokens,
                )
            adaptive = request_manifest(messages, kwargs.get("tools", []), plan)
            self.ledger.output_limit = plan["output_budget"]
        request_manifest = {
            "step": step,
            "input_bytes_upper_bound": upper_token_estimate(
                {"messages": messages, "tools": kwargs.get("tools")}
            ),
            "message_bytes_by_role": {
                role: sum(
                    len(json.dumps(v, ensure_ascii=False).encode())
                    for v in messages
                    if v["role"] == role
                )
                for role in ["system", "user", "assistant", "tool"]
            },
            "tool_schema_bytes": len(
                json.dumps(kwargs.get("tools", []), ensure_ascii=False).encode()
            ),
            "leading_system_sha256": hashlib.sha256(
                messages[0].get("content", "").encode()
            ).hexdigest(),
            "estimate_method": "UTF8 byte upper bound, not provider tokenizer",
            "adaptive_plan": adaptive,
        }
        if perf := current.get():
            perf.data.setdefault("model_requests", []).append(request_manifest)
        try:
            with span("model." + method):
                response = await getattr(self.inner, method)(messages, **kwargs)
            response.message.pop("reasoning_content", None)
            response.metadata["context_manifest"] = request_manifest
            if self.ledger.records:
                last = self.ledger.records[-1]
                scripted = last["model"].startswith(("offline", "scripted"))
                request_manifest["provider_input_tokens"] = (
                    None if scripted else last["input_tokens"]
                )
                request_manifest["provider_output_tokens"] = (
                    None if scripted else last["output_tokens"]
                )
                request_manifest["provider_usage_source"] = (
                    "scripted_unavailable" if scripted else "provider_reported"
                )
            return response
        finally:
            # Hard crash before this transaction leaves unknown provider usage; stop spending.
            async with transaction(self.engine) as s:
                run = await self.fence(s)
                run.usage = usage(self.ledger)
                run.model_inflight = False
                if response:
                    s.add(ModelResponse(run_id=self.run_id, step=step, response=asdict(response)))
            if response and self.fault:
                await self.fault("after_model_persist", step)

    async def complete(self, messages, *, journal_step="route", **kwargs):
        return await self.call("complete", messages, journal_step, **kwargs)

    async def stream_completion(self, messages, *, tools, on_delta, step):
        return await self.call(
            "stream_completion", messages, "model_" + str(step), tools=tools, on_delta=on_delta
        )
