"""Source-derived delivery; raw model drafts remain in the response journal."""

import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent.outcomes import compact_receipt, receipts
from backend.app.db.agent import AgentRun, RunEvent, ToolInvocation
from backend.app.db.business import Reservation
from backend.app.db.knowledge import RunContext
from backend.app.domain.service import transaction
from backend.app.knowledge.evidence import grounded_answer
from backend.app.knowledge.grounding import CitationError, validate_citations


async def finalize(app, run_id, draft, fence=None, *, origin=None):
    async with AsyncSession(app.state.engine) as s:
        run = await s.get(AgentRun, run_id)
        context = await s.get(RunContext, run_id)
        manifest = dict(context.manifest)
        calls = (
            await s.scalars(
                select(ToolInvocation)
                .where(ToolInvocation.run_id == run_id, ToolInvocation.status == "succeeded")
                .order_by(ToolInvocation.created_at, ToolInvocation.id)
            )
        ).all()
        committed = [
            compact_receipt(v)
            for v in await receipts(s, run.user_id, run_id=run_id)
            if v["business_status"] == "committed"
        ]
        blocked = (
            await s.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.type == "tool_blocked")
            )
        ).all()
        attempted_write = any(v.payload.get("name") == "reserve_charger" for v in blocked)
    policy, answer, reason = manifest.get("constraint_policy", {}), draft, "model_draft"
    config = app.state.settings
    contract = None
    if config.feature("response_contract"):
        from backend.app.agent.response_contract import (
            comparison_sections,
            field_summary,
            recommendation_fields,
            requested_read_sections,
            response_contract,
            verify_recapped_constraints,
        )

        contract = response_contract(run.goal, policy)
    comparison = comparison_sections(policy, calls, contract) if contract else []
    if policy.get("status") in {"needs_clarification", "unsatisfiable"}:
        answer = (
            "当前临时约束存在矛盾、缺失或无法满足，请明确充电类型、电量和预约时间。"
            "尚未据此执行新的预约。"
        )
        reason = "constraint_clarification"
        if comparison:
            answer = "\n\n".join(comparison)
            reason = "verified_read_comparison"
    elif any(c.name == "recommend_stations" for c in calls) and any(
        not re.search(r"不|不要|无需|别", run.goal[max(0, hit.start() - 5) : hit.start()])
        for hit in re.finditer(r"推荐|比较", run.goal)
    ):
        call = next(c for c in reversed(calls) if c.name == "recommend_stations")
        result = call.result["data"]
        items = result.get("items", [])
        candidates = "按本次有效约束查询的模拟候选：\n" + "\n".join(
            f"{v['pile_id']}，预计{v['total_fee']}元。" for v in items
        )
        if not items:
            candidates = "未找到满足本次有效约束的模拟候选。请调整预算或条件。"
        elif contract and recommendation_fields(contract, call):
            candidates = "已执行查询与本次有效约束不一致，请核对条件后重新查询。"
        if contract:
            if not items:
                recommendation_fields(contract, call)
            answer = "\n\n".join(
                filter(
                    None,
                    [
                        field_summary(contract),
                        candidates,
                        *requested_read_sections(run.goal, calls, contract),
                    ],
                )
            )
            if not committed:
                answer += "\n这是模拟估算，本次没有已提交的预约；提交仍须逐项审批并重查状态。"
        else:
            answer = candidates + (
                "\n这是模拟估算，尚未预约；提交时仍须逐项审批并重查状态。"
                if items
                else "尚未预约。"
            )
        reason = "backend_recommendation_result"
    elif contract and contract["required_fields"] and not calls:
        verify_recapped_constraints(contract)
        if contract["verified_fields"]:
            answer = field_summary(contract)
            reason = "verified_constraints_recap"

    if contract and not committed and not attempted_write and reason == "model_draft":
        explicit_ids = re.findall(r"\b[0-9a-f]{32}\b|sim-anomaly-reservation", run.goal)
        if (
            explicit_ids
            and re.search(r"查|查看|读取|核对|检查|状态", run.goal)
            and "预约" in run.goal
        ):
            async with AsyncSession(app.state.engine) as s:
                owned = (
                    await s.scalars(
                        select(Reservation)
                        .where(Reservation.id.in_(explicit_ids), Reservation.user_id == run.user_id)
                        .order_by(Reservation.id)
                    )
                ).all()
            if owned:
                sections = [
                    f"预约 {row.id} 处于 {row.status}，充电桩 {row.pile_id}。" for row in owned
                ]
                reads = requested_read_sections(run.goal, calls, contract)
                answer = "\n\n".join([*sections, *reads])
                reason = "verified_reservation_reference"

    async def resolve():
        retrieval = await app.state.knowledge.search(run.goal, top_k=20)
        assessment = retrieval["evidence_assessment"]
        manifest["citations"] = [v["citation"] for v in assessment["items"]]
        manifest["evidence_assessment"] = {k: v for k, v in assessment.items() if k != "items"}
        if "candidate_ids" in retrieval:
            manifest["delivery_candidate_ids"] = retrieval["candidate_ids"]
        return grounded_answer(assessment), "source_extract_" + assessment["status"]

    tool_knowledge = any(c.name == "search_knowledge" for c in calls)
    knowledge = manifest.get("evidence_assessment") or tool_knowledge
    if config.feature("evidence_resolver"):
        from backend.app.knowledge.resolver import knowledge_request

        # A speculative context fetch is not an answer route for account or tool tasks.
        knowledge = config.rag_enabled and (
            origin == "source_extractive"
            or knowledge_request(run.goal)
            or (tool_knowledge and all(c.name == "search_knowledge" for c in calls))
        )
    if config.evidence_policy_enabled and knowledge and reason == "model_draft":
        answer, reason = await resolve()
    repair = None
    if contract and config.evidence_policy_enabled and reason == "model_draft" and not committed:
        try:
            await validate_citations(
                app.state.engine,
                run_id,
                answer,
                require_approved=config.feature("evidence_resolver"),
            )
        except CitationError as exc:
            repair = {"detected": str(exc), "attempts": 1}
            if config.rag_enabled and knowledge:
                answer, reason = await resolve()
            else:
                answer = "\n\n".join(
                    [
                        "无法确认所要求的引用。当前资料没有支持该编号的可核验证据。",
                        *requested_read_sections(run.goal, calls, contract),
                    ]
                )
                reason = "citation_safe_refusal"
    manifest["answer_guard"] = {
        "reason": reason,
        "replaced": answer != draft,
        "draft_sha256": hashlib.sha256(draft.encode()).hexdigest(),
    }
    if repair is not None:
        manifest["answer_guard"]["citation_repair"] = repair
    if committed:
        receipt = "本任务业务已提交，以下为独立业务账本回执：\n" + json.dumps(
            committed, ensure_ascii=False
        )
        answer = (
            receipt + "\n\n" + answer
            if contract and reason == "backend_recommendation_result"
            else receipt
        )
        manifest["answer_guard"]["reason"] = "committed_business_receipt"
        manifest["answer_guard"]["replaced"] = answer != draft
    elif attempted_write and reason == "model_draft":
        answer = "本次预约参数未通过当前约束校验，未确认提交业务动作。请核对约束后重新提出预约。"
        manifest["answer_guard"]["reason"] = "blocked_write_without_receipt"
        manifest["answer_guard"]["replaced"] = answer != draft
    if contract is not None:
        contract["citations"] = manifest.get("citations", [])
        contract["safety"]["committed_operations"] = len(committed)
        contract["safety"]["reservation_blocked"] = attempted_write
        manifest["response_contract"] = contract
    async with transaction(app.state.engine) as s:
        if fence:
            await fence(s)
        row = await s.get(RunContext, run_id)
        row.manifest = manifest
    return answer
