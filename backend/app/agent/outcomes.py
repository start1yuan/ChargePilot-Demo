"""Read-only business receipts from the authoritative transaction ledger.

No second result table: a second commit would recreate the lost-result window.
"""

from sqlalchemy import select

from backend.app.db.agent import AgentRun, ModelResponse, ToolInvocation
from backend.app.db.business import IdempotencyRecord
from backend.app.domain import service


def compact_receipt(receipt):
    """Context pointer, not a second authority or a copy of the full tariff payload."""
    result = receipt["result"] or {}
    return {
        "operation_id": receipt["operation_id"],
        "run_id": receipt["run_id"],
        "action": receipt["action"],
        "business_status": receipt["business_status"],
        "resources": {
            key: {
                k: value[k]
                for k in ["id", "status", "estimated_total", "amount", "credit_held"]
                if k in value
            }
            for key, value in result.items()
            if isinstance(value, dict) and "id" in value
        },
        "source": receipt["source"],
        "notice": receipt["notice"],
    }


async def receipts(s, user_id, run_id=None, session_id=None):
    statement = (
        select(ToolInvocation, IdempotencyRecord)
        .join(AgentRun, AgentRun.id == ToolInvocation.run_id)
        .outerjoin(
            IdempotencyRecord,
            (IdempotencyRecord.request_key == ToolInvocation.id)
            & (IdempotencyRecord.user_id == ToolInvocation.user_id)
            & (IdempotencyRecord.kind == ToolInvocation.name),
        )
        .where(ToolInvocation.user_id == user_id, ToolInvocation.read_only.is_(False))
        .order_by(ToolInvocation.created_at, ToolInvocation.id)
    )
    if run_id:
        statement = statement.where(AgentRun.id == run_id)
    if session_id:
        statement = statement.where(AgentRun.session_id == session_id)
    result = []
    for invocation, ledger in (await s.execute(statement)).all():
        result.append(
            {
                "operation_id": invocation.id,
                "run_id": invocation.run_id,
                "action": invocation.name,
                "business_status": "committed" if ledger else "unconfirmed",
                "result": ledger.result if ledger else None,
                "ledger_id": ledger.id if ledger else None,
                "source": "transactional_idempotency_ledger",
                "invocation_status": invocation.status,
                "notice": "历史提交回执，不表示资源当前状态；无账本时不推断未执行",
            }
        )
    return result


async def outcome(s, run):
    items = await receipts(s, run.user_id, run_id=run.id)
    origin = run.usage.get("answer_origin", "model_or_verified_source")
    generated = bool(run.answer) and origin not in {
        "source_extractive",
        "deterministic_tool",
        "deterministic_business_result",
    }
    if not generated:
        responses = (
            await s.scalars(
                select(ModelResponse).where(
                    ModelResponse.run_id == run.id, ModelResponse.step.like("model_%")
                )
            )
        ).all()
        generated = any(
            v.response.get("message", {}).get("content")
            and not v.response.get("message", {}).get("tool_calls")
            for v in responses
        )
    return {
        "workflow_status": run.status,
        "answer_origin": origin,
        "answer_generation_status": "generated" if generated else "not_recorded",
        "answer_status_basis": "answer_status denotes accepted and persisted final answer",
        "answer_status": "generated"
        if run.answer
        else ("failed" if run.status in {"failed", "cancelled"} else "pending"),
        "committed_operations": sum(v["business_status"] == "committed" for v in items),
        "receipts": items,
        "error_code": run.error_code,
    }


async def public_run(s, run):
    return {**service.public(run), "outcome": await outcome(s, run)}
