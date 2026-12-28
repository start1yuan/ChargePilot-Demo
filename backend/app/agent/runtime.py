import asyncio
import hashlib
import time
from contextlib import AsyncExitStack
from uuid import uuid4

import httpx
from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.control import UserCancelled, UserPaused, check_active
from backend.app.agent.executor import Executor
from backend.app.agent.graph import build_graph
from backend.app.agent.journal import JournalGateway
from backend.app.agent.performance import Performance, current, span, usage
from backend.app.agent.persistence import checkpointer
from backend.app.agent.tools import registry
from backend.app.db.agent import (
    AgentRun,
    Approval,
    ChatMessage,
    Conversation,
    RunEvent,
    ToolInvocation,
)
from backend.app.db.knowledge import MemoryState, RunContext
from backend.app.domain.service import transaction
from experiments.native_loop.budget import BudgetExceeded, UsageLedger
from experiments.native_loop.gateway import DeepSeekGateway

TERMINAL = {"succeeded", "failed", "cancelled"}
ACTIVE = {"created", "running", "waiting_approval", "paused"}


class LeaseLost(Exception):
    pass


class Runtime:
    """DB queue with fencing leases, embedded locally or run in a separate process."""

    def __init__(self, app):
        self.app, self.engine, self.settings = app, app.state.engine, app.state.settings
        self.owner, self.tasks, self.stack = uuid4().hex, {}, AsyncExitStack()
        self.poller, self.saver = None, None
        self.last_poll = 0
        self.wakeup = asyncio.Event()
        self.ready_at = None
        self.process_started_at = None
        self.open_ms = None
        self.http_client = None
        self.model_slots = asyncio.Semaphore(self.settings.harness_model_concurrency)

    async def open(self, force_worker=False):
        if not force_worker and self.settings.agent_worker_mode != "embedded":
            return
        started = time.perf_counter()
        if self.settings.feature("http_pool"):
            self.http_client = httpx.AsyncClient(
                limits=httpx.Limits(
                    max_connections=self.settings.harness_model_concurrency,
                    max_keepalive_connections=self.settings.harness_model_concurrency,
                ),
                timeout=httpx.Timeout(
                    self.settings.llm_timeout_seconds, connect=5, write=10, pool=5
                ),
            )
        self.saver = await self.stack.enter_async_context(checkpointer(self.settings))
        self.ready_at = time.time()
        self.open_ms = round((time.perf_counter() - started) * 1000, 3)
        self.poller = asyncio.create_task(self.poll())

    def notify(self):
        if self.settings.feature("queue_notify"):
            self.wakeup.set()

    def task_done(self, rid):
        self.tasks.pop(rid, None)
        self.notify()

    async def poll(self):
        while True:
            self.wakeup.clear()
            try:
                if len(self.tasks) < 2:
                    actionable = (
                        select(Approval.id)
                        .join(ToolInvocation, Approval.id == ToolInvocation.id)
                        .where(
                            Approval.run_id == AgentRun.id,
                            ToolInvocation.result.is_(None),
                            or_(Approval.status != "pending", Approval.expires_at <= time.time()),
                        )
                        .exists()
                    )
                    async with AsyncSession(self.engine) as s:
                        ids = (
                            await s.scalars(
                                select(AgentRun.id)
                                .where(
                                    AgentRun.status.in_(["created", "running", "waiting_approval"]),
                                    AgentRun.lease_until < time.time(),
                                    or_(
                                        AgentRun.status != "waiting_approval",
                                        AgentRun.cancel_requested,
                                        actionable,
                                    ),
                                )
                                .order_by(AgentRun.created_at)
                                .limit(20)
                            )
                        ).all()
                    for rid in ids:
                        if rid not in self.tasks and len(self.tasks) < 2:
                            lease = await self.claim(rid, observed_at=time.time())
                            if lease is not None:
                                task = asyncio.create_task(self.execute(rid, lease))
                                self.tasks[rid] = task
                                task.add_done_callback(lambda done, key=rid: self.task_done(key))
                self.last_poll = time.time()
            except OperationalError:
                # Readiness reports missing migrations; no execution is attempted.
                pass
            if self.settings.feature("queue_notify"):
                try:
                    await asyncio.wait_for(self.wakeup.wait(), self.settings.agent_poll_seconds)
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(self.settings.agent_poll_seconds)

    async def claim(self, rid, observed_at=None):
        async with transaction(self.engine) as s:
            run = (
                await s.scalars(select(AgentRun).where(AgentRun.id == rid).with_for_update())
            ).one()
            if (
                run.status not in {"created", "running", "waiting_approval"}
                or run.lease_until > time.time()
            ):
                return None
            if run.status == "waiting_approval" and not run.cancel_requested:
                approvals = (
                    await s.scalars(
                        select(Approval)
                        .join(ToolInvocation, Approval.id == ToolInvocation.id)
                        .where(Approval.run_id == rid, ToolInvocation.result.is_(None))
                    )
                ).all()
                if approvals and all(
                    a.status == "pending" and a.expires_at > time.time() for a in approvals
                ):
                    return None
            previous_status, previous_deadline = run.status, run.lease_until
            claimed_at = time.time()
            run.status, run.lease_owner = "running", self.owner
            run.lease_version += 1
            run.lease_until = claimed_at + self.settings.agent_lease_seconds
            if self.settings.harness_metrics_enabled:
                previous = run.usage or {}
                perf = dict(previous.get("performance", {}))
                perf["claims"] = [
                    *perf.get("claims", [])[-31:],
                    {
                        "lease_version": run.lease_version,
                        "previous_status": previous_status,
                        "claimed_at": claimed_at,
                        "previous_lease_deadline": previous_deadline,
                        "last_lease_extension_at": previous_deadline
                        - self.settings.agent_lease_seconds
                        if previous_deadline
                        else None,
                        "after_expiry_ms": round((claimed_at - previous_deadline) * 1000, 3)
                        if previous_deadline
                        else None,
                        "scan_to_claim_ms": round((claimed_at - observed_at) * 1000, 3)
                        if observed_at is not None
                        else None,
                        "worker_ready_at": self.ready_at,
                        "worker_open_ms": self.open_ms,
                        "process_started_at": self.process_started_at,
                    },
                ]
                run.usage = {**previous, "performance": perf}
            return run.lease_version

    async def fence(self, s, rid, version):
        run = (await s.scalars(select(AgentRun).where(AgentRun.id == rid).with_for_update())).one()
        if (
            run.lease_owner != self.owner
            or run.lease_version != version
            or run.lease_until < time.time()
        ):
            raise LeaseLost()
        return run

    async def emit(self, rid, version, kind, payload):
        async with transaction(self.engine) as s:
            run = await self.fence(s, rid, version)
            self.event(s, run, kind, payload)
        if perf := current.get():
            perf.mark("first_visible_event_ms")

    @staticmethod
    def event(s, run, kind, payload):
        run.next_event_seq += 1
        s.add(RunEvent(run_id=run.id, seq=run.next_event_seq, type=kind, payload=payload))

    async def control(self, rid, version):
        async with transaction(self.engine) as s:
            run = await self.fence(s, rid, version)
            if run.error_code == "MEMORY_CONTEXT_INVALIDATED":
                raise BudgetExceeded("MEMORY_CONTEXT_INVALIDATED")
            context = await s.get(RunContext, rid)
            state = await s.get(MemoryState, run.user_id)
            if context and context.memory_epoch != (state.epoch if state else 0):
                raise BudgetExceeded("MEMORY_CONTEXT_INVALIDATED")
            if context:
                from backend.app.knowledge.grounding import validate_memory_liveness

                await validate_memory_liveness(s, context)
            check_active(run)

    async def heartbeat(self, rid, version, current, clock):
        while True:
            await asyncio.sleep(self.settings.agent_lease_seconds / 3)
            try:
                async with transaction(self.engine) as s:
                    run = await self.fence(s, rid, version)
                    now = time.monotonic()
                    run.active_seconds += now - clock[0]
                    clock[0] = now
                    run.lease_until = time.time() + self.settings.agent_lease_seconds
            except LeaseLost:
                current.cancel()
                return

    async def finish(self, rid, version, status, ledger, clock, answer="", error=None):
        from backend.app.agent.outcomes import outcome

        async with transaction(self.engine) as s:
            run = await self.fence(s, rid, version)
            if status == "succeeded":
                check_active(run)
            run.status, run.answer, run.error_code = status, answer, error
            if perf := current.get():
                if answer:
                    perf.mark("first_answer_ms")
            run.active_seconds += time.monotonic() - clock[0]
            if perf:
                perf.data["active_ms"] = round(run.active_seconds * 1000, 3)
            run.usage = usage(ledger)
            clock[0] = time.monotonic()
            run.lease_owner, run.lease_until = None, 0
            if answer:
                session = (
                    await s.scalars(
                        select(Conversation)
                        .where(Conversation.id == run.session_id)
                        .with_for_update()
                    )
                ).one()
                session.next_message_seq += 1
                s.add(
                    ChatMessage(
                        id=uuid4().hex,
                        conversation_id=session.id,
                        role="assistant",
                        content=answer,
                        sequence=session.next_message_seq,
                    )
                )
                if self.settings.evidence_policy_enabled:
                    self.event(
                        s,
                        run,
                        "answer_delta",
                        {"text": answer, "delivery": "validated_and_persisted"},
                    )
            kind = "run_finished" if status == "succeeded" else "run_" + status
            self.event(
                s,
                run,
                kind,
                {
                    "status": status,
                    "answer": answer,
                    "error_code": error,
                    "usage": run.usage,
                    "outcome": await outcome(s, run),
                },
            )

    async def execute(self, rid, version):
        config = self.settings
        perf = Performance() if config.harness_metrics_enabled else None
        perf_token = current.set(perf)
        ledger = UsageLedger(
            config.run_max_steps,
            config.token_budget,
            config.run_cost_budget_usd,
            config.llm_input_usd_per_million,
            config.llm_output_usd_per_million,
        )
        inner, heartbeat, clock = None, None, [time.monotonic()]

        async def fence(s):
            return await self.fence(s, rid, version)

        async def emit(kind, payload):
            # Do not publish an unverified draft which a later guard will retract.
            if kind == "answer_delta" and config.evidence_policy_enabled:
                return
            await self.emit(rid, version, kind, payload)

        async def finish(status, answer="", error=None):
            await self.finish(rid, version, status, ledger, clock, answer, error)

        try:
            async with AsyncSession(self.engine) as db:
                run = await db.get(AgentRun, rid)
                uid, sid, goal = run.user_id, run.session_id, run.goal
                if perf:
                    perf.user_scope = hashlib.sha256(("chargepilot:" + uid).encode()).hexdigest()
                if perf:
                    previous = run.usage.get("performance", {})
                    submitted = previous.get("submitted_at_epoch", perf.started_epoch)
                    perf.restore(previous, version, submitted)
                ledger.records = list(run.usage.get("requests", []))
                inflight, remaining = (
                    run.model_inflight,
                    config.run_timeout_seconds - run.active_seconds,
                )
            await self.control(rid, version)
            if inflight:
                raise BudgetExceeded("UNKNOWN_MODEL_USAGE_AFTER_CRASH")
            if remaining <= 0:
                raise BudgetExceeded("run_time_budget")
            deadline = time.monotonic() + remaining
            ledger.deadline = deadline
            heartbeat = asyncio.create_task(
                self.heartbeat(rid, version, asyncio.current_task(), clock)
            )
            await emit(
                "run_started",
                {
                    "run_id": rid,
                    "session_id": sid,
                    "execution": "S3_lease_worker",
                    "lease_version": version,
                },
            )
            factory = getattr(self.app.state, "agent_gateway_factory", DeepSeekGateway)
            if (
                self.http_client is not None
                and isinstance(factory, type)
                and issubclass(factory, DeepSeekGateway)
            ):
                inner = factory(
                    config, ledger, http_client=self.http_client, model_slots=self.model_slots
                )
            else:
                inner = factory(config, ledger)
            fault = getattr(self.app.state, "agent_fault_hook", None)
            gateway = JournalGateway(inner, self.engine, rid, fence, fault, config)
            if config.feature("stable_prefix"):
                ledger.user_scope = hashlib.sha256(("chargepilot:" + uid).encode()).hexdigest()
            executor = Executor(
                self.engine,
                registry(self.engine, uid, config, self.app.state.knowledge, self.app.state.memory),
                rid,
                uid,
                fence,
                emit,
                getattr(self.app.state, "agent_fault_hook", None),
            )
            graph = build_graph(
                gateway, executor, config, emit, lambda: self.control(rid, version), self.saver
            )
            graph_config = {
                "configurable": {"thread_id": rid},
                "recursion_limit": config.run_max_steps * 4 + 30,
            }
            with span("checkpoint.load"):
                snapshot = await graph.aget_state(graph_config)
            if snapshot.values:
                from langgraph.types import Command

                value = Command(resume=True) if any(t.interrupts for t in snapshot.tasks) else None
                await emit("run_recovering", {"checkpoint": True})
            else:
                async with asyncio.timeout_at(deadline):
                    messages, manifest = await self.app.state.context_builder.build(
                        rid, uid, sid, goal, gateway
                    )
                await emit("context_built", manifest)
                value = {
                    "messages": messages,
                    "pending_calls": [],
                    "model_steps": 0,
                    "tool_calls": 0,
                    "answer": "",
                    "intent": "general",
                }
            with span("graph"):
                async with asyncio.timeout_at(deadline):
                    result = await graph.ainvoke(value, graph_config, durability="sync")
            ledger.answer_origin = result.get("answer_origin", "model_or_verified_source")
            await self.control(rid, version)
            if result.get("__interrupt__"):
                await finish("waiting_approval")
            elif result["answer"].strip():
                from backend.app.knowledge.grounding import normalize_citations, validate_citations

                result["answer"] = normalize_citations(result["answer"])
                from backend.app.agent.final_guard import finalize

                async with asyncio.timeout_at(deadline):
                    result["answer"] = await finalize(
                        self.app, rid, result["answer"], fence, origin=ledger.answer_origin
                    )
                    await validate_citations(
                        self.engine,
                        rid,
                        result["answer"],
                        require_approved=config.feature("evidence_resolver"),
                    )
                if fault:
                    await fault("before_final_persist", rid)
                await finish("succeeded", result["answer"])
            else:
                raise RuntimeError("EMPTY_ANSWER")
        except UserCancelled:
            await finish("cancelled", error="USER_CANCELLED_SIDE_EFFECTS_NOT_REVERSED")
        except UserPaused:
            await finish("paused")
        except LeaseLost:
            pass
        except asyncio.CancelledError:
            try:
                await asyncio.shield(finish("created", error="WORKER_STOPPED_RECOVERABLE"))
            except LeaseLost:
                pass
        except Exception as exc:
            code = str(exc) if isinstance(exc, BudgetExceeded) else type(exc).__name__
            await finish("failed", error=code)
        finally:
            if heartbeat:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            if inner:
                await inner.close()
            current.reset(perf_token)

    async def close(self):
        if self.poller:
            self.poller.cancel()
            await asyncio.gather(self.poller, return_exceptions=True)
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.stack.aclose()
        if self.http_client:
            await self.http_client.aclose()
