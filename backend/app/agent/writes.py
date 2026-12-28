"""Simulated write proposals. Confirmation is provided by server-side Approval, never by LLM."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator
from sqlalchemy import select

from backend.app.api.business import Reserve
from backend.app.db.business import ChargingOrder, ChargingPile, Reservation, TariffRule
from backend.app.domain import service
from backend.app.domain.pricing import estimate_cost
from experiments.native_loop.tools import StrictArgs


class ReserveArgs(StrictArgs):
    pile_id: str = Field(min_length=1, max_length=120)
    starts_at: datetime
    energy_kwh: Decimal = Field(gt=0, le=200, allow_inf_nan=False, decimal_places=4)
    use_credit: bool = False

    @field_validator("starts_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Timezone required")
        return value.astimezone(UTC)


class CancelArgs(StrictArgs):
    reservation_id: str = Field(min_length=1, max_length=64)


class PayArgs(StrictArgs):
    bill_id: str = Field(min_length=1, max_length=64)


class TicketArgs(PayArgs):
    category: Literal["billing", "equipment", "refund", "other"]
    description: str = Field(min_length=3, max_length=2000)


async def preview(s, user_id, name, args):
    if name == "reserve_charger":
        pile = await s.get(ChargingPile, args.pile_id, with_for_update=True)
        if pile is None or not pile.simulated:
            service.fail("SIMULATED_RESOURCE_REQUIRED", 422)
        tariff = (
            await s.scalars(
                select(TariffRule).where(TariffRule.station_id == pile.station_id).with_for_update()
            )
        ).one()
        cost = estimate_cost(
            args.energy_kwh,
            pile.observed_max_power_kw,
            args.starts_at,
            {
                "version": tariff.version,
                "timezone": tariff.timezone,
                "windows": tariff.windows,
                "service_fee_per_kwh": str(tariff.service_fee_per_kwh),
            },
        )
        return {
            "action": name,
            "station_id": pile.station_id,
            "pile_id": pile.id,
            "estimated_total": cost["total_fee"],
            "starts_at": cost["starts_at"],
            "ends_at": cost["ends_at"],
            "tariff_version": tariff.version,
            "pile_status": pile.status,
            "power_kw": str(pile.observed_max_power_kw),
            "tariff_fingerprint": hashlib.sha256(
                json.dumps(
                    {
                        "windows": tariff.windows,
                        "service_fee": str(tariff.service_fee_per_kwh),
                        "timezone": tariff.timezone,
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest(),
            "use_credit": args.use_credit,
            "simulated": True,
        }
    if name == "cancel_reservation":
        value = await service.owned(s, Reservation, args.reservation_id, user_id)
        return {
            "action": name,
            "reservation_id": value.id,
            "status": value.status,
            "credit_held": str(value.credit_held),
            "simulated": True,
        }
    order = await service.owned(s, ChargingOrder, args.bill_id, user_id)
    if name == "create_simulated_payment":
        return {
            "action": name,
            "bill_id": order.id,
            "amount": str(order.total_fee),
            "status": order.status,
            "simulated": True,
        }
    return {
        "action": name,
        "bill_id": order.id,
        "category": args.category,
        "description": args.description,
        "simulated": True,
    }


async def reserve(s, user_id, args):
    return await service.reserve(
        s, user_id, Reserve.model_validate({**args.model_dump(), "confirmed": True})
    )


async def cancel(s, user_id, args):
    return await service.cancel(s, user_id, args.reservation_id)


async def pay(s, user_id, args):
    return await service.pay(s, user_id, args.bill_id)


async def ticket(s, user_id, args):
    return await service.ticket(s, user_id, args.bill_id, args)
