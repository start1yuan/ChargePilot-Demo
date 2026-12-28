import asyncio
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StationArgs(StrictArgs):
    station_id: str = Field(pattern=r"^fixture-0[12]$")


class CostArgs(StrictArgs):
    energy_kwh: Decimal = Field(gt=0, le=200, allow_inf_nan=False)
    price_per_kwh: Decimal = Field(gt=0, le=10, allow_inf_nan=False)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Any
    timeout_seconds: float = 2

    def schema(self):
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_model.model_json_schema(),
            },
        }


class ToolRegistry:
    """S0 read-only whitelist. Product role/approval executor is introduced in S3."""

    def __init__(self, tools: list[Tool]):
        self.tools = {t.name: t for t in tools}
        if len(self.tools) != len(tools):
            raise ValueError("duplicate tool name")

    def schemas(self):
        return [t.schema() for t in self.tools.values()]

    async def execute(self, name, raw_args):
        tool = self.tools.get(name)
        if tool is None:
            return {"ok": False, "code": "TOOL_NOT_ALLOWED"}
        try:
            args = tool.args_model.model_validate_json(raw_args)
        except (ValidationError, ValueError, TypeError):
            return {"ok": False, "code": "INVALID_TOOL_ARGUMENTS"}
        try:
            async with asyncio.timeout(tool.timeout_seconds):
                result = await tool.handler(args)
            if len(json.dumps(result, ensure_ascii=False).encode()) > 16_384:
                return {"ok": False, "code": "TOOL_RESULT_TOO_LARGE"}
            return {"ok": True, "data": result}
        except TimeoutError:
            return {"ok": False, "code": "TOOL_TIMEOUT"}
        except Exception:
            return {"ok": False, "code": "TOOL_FAILED"}


async def tariff(args: StationArgs):
    price = "0.80" if args.station_id == "fixture-01" else "1.20"
    return {
        "station_id": args.station_id,
        "price_per_kwh": price,
        "currency": "CNY",
        "simulated": True,
        "source": "s0_fixture_v1",
        "tariff_version": "fixture-v1",
    }


async def power(args: StationArgs):
    return {
        "station_id": args.station_id,
        "power_kw": 120,
        "simulated": True,
        "source": "s0_fixture_v1",
    }


async def cost(args: CostArgs):
    value = (args.energy_kwh * args.price_per_kwh).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return {
        "total": str(value),
        "currency": "CNY",
        "simulated": True,
        "assumption": "S0 flat tariff fixture; excludes service fee",
    }


def fixture_registry():
    return ToolRegistry(
        [
            Tool(
                "lookup_fixture_tariff",
                "查询 S0 模拟样本站点电价，不代表真实站点",
                StationArgs,
                tariff,
            ),
            Tool("lookup_fixture_power", "查询 S0 模拟样本站点额定功率", StationArgs, power),
            Tool("calculate_fixture_cost", "计算已知电价与电量的模拟金额", CostArgs, cost),
        ]
    )
