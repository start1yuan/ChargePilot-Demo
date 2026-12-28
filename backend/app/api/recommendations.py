from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.business import Body, haversine
from backend.app.db.business import ChargingPile, ChargingStation, TariffRule
from backend.app.domain.pricing import estimate_cost

router = APIRouter(prefix="/api")


class Recommendation(Body):
    energy_kwh: Decimal = Field(gt=0, le=200, allow_inf_nan=False)
    starts_at: datetime
    budget: Decimal = Field(default=Decimal("50"), gt=0, le=10000, allow_inf_nan=False)
    lat: float = Field(default=39.9, ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(default=116.39, ge=-180, le=180, allow_inf_nan=False)
    charging_type: Literal["all", "ac", "dc"] = "all"

    @model_validator(mode="after")
    def timezone_required(self):
        if self.starts_at.tzinfo is None:
            raise ValueError("Timezone-aware start required")
        return self


@router.post("/recommendations")
async def recommend(body: Recommendation, request: Request):
    return await recommend_candidates(request.app.state.engine, request.app.state.settings, body)


async def recommend_candidates(engine, settings, body):
    async with AsyncSession(engine) as s:
        records = (
            await s.execute(
                select(ChargingPile, ChargingStation, TariffRule)
                .join(ChargingStation, ChargingPile.station_id == ChargingStation.id)
                .join(TariffRule, TariffRule.station_id == ChargingStation.id)
                .where(ChargingPile.simulated.is_(True), ChargingPile.status == "available")
                .order_by(ChargingStation.id, ChargingPile.id)
                .limit(200)
            )
        ).all()
        candidates = []
        for pile, station, tariff in records:
            if body.charging_type != "all" and pile.equipment_classification != (
                "交流设备" if body.charging_type == "ac" else "直流设备"
            ):
                continue
            try:
                estimate = estimate_cost(
                    body.energy_kwh,
                    pile.observed_max_power_kw,
                    body.starts_at,
                    {
                        "version": tariff.version,
                        "timezone": tariff.timezone,
                        "windows": tariff.windows,
                        "service_fee_per_kwh": str(tariff.service_fee_per_kwh),
                    },
                )
            except ValueError:
                continue
            if Decimal(estimate["total_fee"]) > body.budget:
                continue
            candidates.append(
                {
                    "station_id": station.id,
                    "pile_id": pile.id,
                    "display_name": station.display_name,
                    "total_fee": estimate["total_fee"],
                    "duration_seconds": estimate["duration_seconds"],
                    "power_kw": float(pile.observed_max_power_kw),
                    "distance_m": haversine(
                        body.lat, body.lon, float(station.latitude), float(station.longitude)
                    ),
                    "simulated": True,
                }
            )
        weights = [
            settings.recommendation_cost_weight,
            settings.recommendation_distance_weight,
            settings.recommendation_power_weight,
        ]
        if sum(weights) <= 0:
            weights = [0.5, 0.3, 0.2]
        weights = [w / sum(weights) for w in weights]
        dimensions = [
            [float(c["total_fee"]) for c in candidates],
            [c["distance_m"] for c in candidates],
            [c["power_kw"] for c in candidates],
        ]
        for c in candidates:
            raw = [float(c["total_fee"]), c["distance_m"], c["power_kw"]]
            parts = []
            for i, values in enumerate(dimensions):
                lo, hi = min(values), max(values)
                score = 0 if hi == lo else ((hi - raw[i]) if i == 2 else (raw[i] - lo)) / (hi - lo)
                parts.append(round(score, 6))
            c["score_components"] = dict(zip(("cost", "distance", "power"), parts, strict=True))
            c["score"] = round(sum(w * v for w, v in zip(weights, parts, strict=True)), 6)
            c["distance_m"] = round(c["distance_m"], 2)
        chosen, seen = [], set()
        for c in sorted(candidates, key=lambda c: (c["score"], c["station_id"], c["pile_id"])):
            if c["station_id"] not in seen:
                seen.add(c["station_id"])
                chosen.append(c)
        return {
            "items": chosen[:3],
            "weights": dict(zip(("cost", "distance", "power"), weights, strict=True)),
            "simulated": True,
            "hard_budget": str(body.budget),
            "score_direction": "lower_is_better",
            "notice": "模拟费率、可用状态和坐标；距离为直线；"
            "未检查具体预约时段库存，提交预约时再次校验",
        }
