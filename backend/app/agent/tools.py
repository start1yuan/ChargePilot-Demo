"""Server-bound read-only domain tools. Write governance is a separate S3 gate."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.agent import writes
from backend.app.api.business import Plan
from backend.app.api.recommendations import Recommendation, recommend_candidates
from backend.app.db.business import (
    ChargingOrder,
    ChargingPile,
    ChargingSession,
    ChargingStation,
    CreditAccount,
    HistoricalTransaction,
    TariffRule,
)
from backend.app.domain import service
from backend.app.domain.pricing import estimate_cost
from experiments.native_loop.tools import StrictArgs, Tool, ToolRegistry


@dataclass(frozen=True)
class ProductTool(Tool):
    required_roles: tuple[str, ...] = ("user", "admin")
    read_only: bool = True
    max_retries: int = 1
    concurrency_group: str = "read"
    approval_policy: str = "none"
    version: str = "1"


class Search(StrictArgs):
    source: Literal["public", "simulated"] = "public"
    charging_type: Literal["all", "dc", "ac"] = "all"
    query: str = Field(default="", max_length=100)


class StationID(StrictArgs):
    station_id: str = Field(max_length=80)


class BillID(StrictArgs):
    bill_id: str = Field(max_length=64)


class Cost(Plan):
    pass


class NoArgs(StrictArgs):
    pass


class KnowledgeQuery(StrictArgs):
    query: str = Field(min_length=1, max_length=500)


class SourceQuery(StrictArgs):
    message_ids: list[str] = Field(min_length=1, max_length=4)


def registry(engine, user_id, settings=None, knowledge=None, memory=None):
    async def recommend(args):
        return await recommend_candidates(engine, settings, args)

    async def stations(args):
        filters = [ChargingStation.simulated.is_(args.source == "simulated")]
        if args.query:
            filters.append(ChargingStation.display_name.contains(args.query, autoescape=True))
        if args.charging_type != "all":
            filters.append(
                (
                    ChargingStation.dc_charging_gun_num
                    if args.charging_type == "dc"
                    else ChargingStation.ac_charging_gun_num
                )
                > 0
            )
        async with AsyncSession(engine) as s:
            count = await s.scalar(
                select(func.count()).select_from(ChargingStation).where(*filters)
            )
            items = (
                await s.scalars(
                    select(ChargingStation).where(*filters).order_by(ChargingStation.id).limit(3)
                )
            ).all()
            return {
                "items": [service.public(v) for v in items],
                "total": count,
                "notice": "公开站点无精确坐标、实时状态和当前价格；模拟站点为独立演示资源",
            }

    async def details(args):
        async with AsyncSession(engine) as s:
            station = await s.get(ChargingStation, args.station_id)
            if station is None:
                return {"code": "STATION_NOT_FOUND"}
            piles = (
                await s.scalars(
                    select(ChargingPile)
                    .where(ChargingPile.station_id == station.id)
                    .order_by(ChargingPile.id)
                    .limit(5)
                )
            ).all()
            return {"station": service.public(station), "piles": [service.public(v) for v in piles]}

    async def history(args):
        async with AsyncSession(engine) as s:
            items = (
                await s.scalars(
                    select(HistoricalTransaction)
                    .where(HistoricalTransaction.station_id == args.station_id)
                    .order_by(
                        HistoricalTransaction.charge_start_time.desc(), HistoricalTransaction.id
                    )
                    .limit(3)
                )
            ).all()
            return {
                "items": [service.public(v) for v in items],
                "ownership": "anonymous_public_not_user_orders",
            }

    async def credit(args):
        async with AsyncSession(engine) as s:
            return service.credit_state(await s.get(CreditAccount, user_id))

    async def bill(args):
        async with AsyncSession(engine) as s:
            order = await service.owned(s, ChargingOrder, args.bill_id, user_id)
            session = await s.get(ChargingSession, order.session_id)
            return {
                "order": service.public(order),
                "meter_intervals": session.meter_intervals,
                "fee_components_match": order.energy_fee + order.service_fee == order.total_fee,
            }

    async def cost(args):
        async with AsyncSession(engine) as s:
            pile = await s.get(ChargingPile, args.pile_id)
            if pile is None or not pile.simulated:
                return {"code": "SIMULATED_RESOURCE_REQUIRED"}
            tariff = (
                await s.scalars(select(TariffRule).where(TariffRule.station_id == pile.station_id))
            ).one()
            return estimate_cost(
                args.energy_kwh,
                min(
                    pile.observed_max_power_kw,
                    args.vehicle_max_power_kw or pile.observed_max_power_kw,
                ),
                args.starts_at,
                {
                    "version": tariff.version,
                    "timezone": tariff.timezone,
                    "windows": tariff.windows,
                    "service_fee_per_kwh": str(tariff.service_fee_per_kwh),
                },
            )

    tools = [
        ProductTool(
            "recommend_stations",
            "比较独立模拟站点费用/距离/功率；必须给电网电量和带时区时间，支持硬预算",
            Recommendation,
            recommend,
        ),
        ProductTool(
            "search_stations",
            "按来源和AC/DC查询真实数据库；公开站点只有匿名网格",
            Search,
            stations,
        ),
        ProductTool(
            "get_station_details", "查询站点及最多5个实际历史/模拟桩详情", StationID, details
        ),
        ProductTool(
            "get_station_status",
            "查询明确标注模拟或未知的桩状态，不代表线上实时状态",
            StationID,
            details,
        ),
        ProductTool(
            "query_charging_history",
            "按站点查询实际导入的匿名公开历史，非用户真实订单",
            StationID,
            history,
        ),
        ProductTool(
            "get_credit_balance",
            "查询当前已认证用户的模拟信用，身份由服务端注入",
            NoArgs,
            credit,
        ),
        ProductTool(
            "get_bill_details", "读取当前用户自己的模拟账单，强制资源所有权校验", BillID, bill
        ),
        ProductTool("analyze_charging_bill", "程序检查自己的模拟账单分项与计量证据", BillID, bill),
        ProductTool(
            "calculate_charging_cost",
            "以独立模拟桩费率进行确定性分时计算；需电网电量和带时区时间",
            Cost,
            cost,
        ),
        *[
            ProductTool(
                name,
                description,
                model,
                handler,
                timeout_seconds=10,
                read_only=False,
                max_retries=0,
                concurrency_group="business_write",
                approval_policy="single_operation",
            )
            for name, description, model, handler in [
                (
                    "reserve_charger",
                    "提案预约独立模拟桩；后端审批后才能执行",
                    writes.ReserveArgs,
                    writes.reserve,
                ),
                (
                    "cancel_reservation",
                    "提案取消自己的模拟预约；需单次人工审批",
                    writes.CancelArgs,
                    writes.cancel,
                ),
                (
                    "create_simulated_payment",
                    "提案按后端账单金额模拟支付；需单次人工审批，不是真实资金",
                    writes.PayArgs,
                    writes.pay,
                ),
                (
                    "create_support_ticket",
                    "提案为自己的账单创建模拟售后工单；需单次人工审批",
                    writes.TicketArgs,
                    writes.ticket,
                ),
            ]
        ],
    ]
    if knowledge and settings.rag_enabled:

        async def search_knowledge(args):
            result = await knowledge.search(args.query, top_k=4)
            if "evidence_items" in result:
                return {
                    "items": result["evidence_items"],
                    "evidence_assessment": {
                        k: v for k, v in result["evidence_assessment"].items() if k != "items"
                    },
                    "candidate_count": result["candidate_count"],
                    "answerable": result["answerable"],
                }
            return result

        tools.append(
            ProductTool(
                "search_knowledge",
                "检索有版本和引用的模拟业务手册；无证据时拒绝编造规则",
                KnowledgeQuery,
                search_knowledge,
                timeout_seconds=8,
            )
        )
    if memory and settings.memory_enabled:

        async def preferences(args):
            return await memory.recall(user_id, "充电偏好")

        tools.append(
            ProductTool(
                "get_charging_preferences",
                "读取当前用户已明确保存且有效的充电偏好；不代表支付审批",
                NoArgs,
                preferences,
                timeout_seconds=8,
            )
        )

    async def sources(args):
        from datetime import UTC

        from backend.app.db.agent import ChatMessage, Conversation
        from backend.app.db.knowledge import MemoryState

        async with AsyncSession(engine) as s:
            state = await s.get(MemoryState, user_id)
            values = []
            for identity in args.message_ids:
                message = await s.get(ChatMessage, identity)
                if message is None:
                    service.fail("MESSAGE_SOURCE_NOT_FOUND", 404)
                await service.owned(s, Conversation, message.conversation_id, user_id)
                when = message.created_at
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                if state and when.timestamp() <= state.history_cutoff:
                    service.fail("SOURCE_INVALIDATED_BY_MEMORY_CHANGE", 409)
                values.append(
                    {
                        "id": identity,
                        "role": message.role,
                        "content": message.content,
                        "notice": "原始历史，不是实时业务事实或审批",
                    }
                )
            return {"items": values}

    tools.append(
        ProductTool(
            "read_conversation_sources",
            "按消息ID回查本人有效历史；旧记忆cutoff前来源不可回查",
            SourceQuery,
            sources,
        )
    )
    return ToolRegistry(tools)
