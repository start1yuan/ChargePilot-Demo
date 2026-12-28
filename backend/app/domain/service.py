import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.business import (
    ChargingOrder,
    ChargingPile,
    ChargingSession,
    CreditAccount,
    CreditLedger,
    IdempotencyRecord,
    PaymentRecord,
    RefundRequest,
    Reservation,
    SupportTicket,
    TariffRule,
    User,
)
from backend.app.domain.pricing import estimate_cost


def fail(code, status=409):
    raise HTTPException(status_code=status, detail={"code": code})


def public(entity):
    result = {}
    for col in inspect(type(entity)).columns:
        if col.name in {"password_hash", "location"}:
            continue
        v = getattr(entity, col.name)
        if isinstance(v, Decimal):
            v = str(v)
        elif isinstance(v, datetime):
            v = v.replace(tzinfo=UTC).isoformat() if v.tzinfo is None else v.isoformat()
        elif hasattr(v, "isoformat"):
            v = v.isoformat()
        result[col.name] = v
    return result


@asynccontextmanager
async def transaction(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        try:
            if engine.dialect.name == "sqlite":
                await s.execute(text("BEGIN IMMEDIATE"))
            else:
                await s.begin()
            yield s
            await s.commit()
        except BaseException:
            await s.rollback()
            raise


async def owned(s, model, resource_id, user_id, lock=False):
    query = select(model).where(model.id == resource_id, model.user_id == user_id)
    if lock:
        query = query.with_for_update()
    value = (await s.execute(query)).scalar_one_or_none()
    if value is None:
        fail("RESOURCE_NOT_FOUND", 404)
    return value


async def account(s, user_id):
    value = (
        await s.execute(
            select(CreditAccount).where(CreditAccount.user_id == user_id).with_for_update()
        )
    ).scalar_one()
    return value


def credit_state(value):
    return {
        "limit_amount": str(value.limit_amount),
        "held_amount": str(value.held_amount),
        "outstanding_amount": str(value.outstanding_amount),
        "available_amount": str(value.limit_amount - value.held_amount - value.outstanding_amount),
        "version": value.version,
        "currency": "CNY",
        "simulated": True,
    }


def ledger(s, user_id, action, amount, business_id):
    s.add(
        CreditLedger(
            id=uuid4().hex,
            user_id=user_id,
            action=action,
            amount=amount,
            business_id=business_id,
            operation_id=uuid4().hex,
        )
    )


async def mutate(engine, user_id, kind, key, args, handler):
    digest = hashlib.sha256(
        json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    async with transaction(engine) as s:
        # A database row lock serializes same-user writes across processes; business locks
        # and the Postgres exclusion constraint also protect cross-user reservations.
        await s.execute(select(User).where(User.id == user_id).with_for_update())
        existing = (
            await s.execute(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.user_id == user_id,
                    IdempotencyRecord.kind == kind,
                    IdempotencyRecord.request_key == key,
                )
            )
        ).scalar_one_or_none()
        if existing:
            if existing.args_hash != digest:
                fail("IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_ARGUMENTS")
            return {**existing.result, "idempotent_replay": True}
        result = await handler(s)
        s.add(
            IdempotencyRecord(
                id=uuid4().hex,
                user_id=user_id,
                kind=kind,
                request_key=key,
                args_hash=digest,
                result=result,
            )
        )
        await s.flush()
        return {**result, "idempotent_replay": False}


async def reserve(s, user_id, data):
    pile = (
        await s.execute(
            select(ChargingPile).where(ChargingPile.id == data.pile_id).with_for_update()
        )
    ).scalar_one_or_none()
    if pile is None:
        fail("PILE_NOT_FOUND", 404)
    if not pile.simulated:
        fail("HISTORICAL_RESOURCE_NOT_RESERVABLE")
    if pile.status != "available":
        fail("PILE_UNAVAILABLE")
    if data.starts_at < datetime.now(UTC) - timedelta(seconds=5) or data.starts_at > datetime.now(
        UTC
    ) + timedelta(days=30):
        fail("START_TIME_OUT_OF_RANGE", 422)
    tariff = (
        await s.execute(select(TariffRule).where(TariffRule.station_id == pile.station_id))
    ).scalar_one()
    snapshot = {
        "version": tariff.version,
        "timezone": tariff.timezone,
        "windows": tariff.windows,
        "service_fee_per_kwh": str(tariff.service_fee_per_kwh),
    }
    try:
        estimate = estimate_cost(
            data.energy_kwh, pile.observed_max_power_kw, data.starts_at, snapshot
        )
    except ValueError:
        fail("PLAN_CONSTRAINT_VIOLATION", 422)
    end = datetime.fromisoformat(estimate["ends_at"])
    overlap = (
        await s.execute(
            select(Reservation.id).where(
                Reservation.pile_id == pile.id,
                Reservation.status == "reserved",
                Reservation.starts_at < end,
                Reservation.ends_at > data.starts_at,
            )
        )
    ).first()
    if overlap:
        fail("RESERVATION_CONFLICT")
    total = Decimal(estimate["total_fee"])
    held = total if data.use_credit else Decimal(0)
    value = Reservation(
        id=uuid4().hex,
        user_id=user_id,
        pile_id=pile.id,
        starts_at=data.starts_at,
        ends_at=end,
        energy_kwh=data.energy_kwh,
        estimated_total=total,
        credit_held=held,
        tariff_snapshot=snapshot,
        estimate_snapshot=estimate,
        status="reserved",
        simulated=True,
    )
    if held:
        credit = await account(s, user_id)
        if credit.limit_amount - credit.held_amount - credit.outstanding_amount < held:
            fail("INSUFFICIENT_SIMULATED_CREDIT")
        credit.held_amount += held
        credit.version += 1
        ledger(s, user_id, "hold", held, value.id)
    s.add(value)
    await s.flush()
    return {"reservation": public(value), "estimate": estimate}


async def cancel(s, user_id, reservation_id):
    value = await owned(s, Reservation, reservation_id, user_id, True)
    if value.status != "reserved":
        fail("INVALID_RESERVATION_STATE")
    if value.credit_held:
        credit = await account(s, user_id)
        credit.held_amount -= value.credit_held
        credit.version += 1
        ledger(s, user_id, "release", value.credit_held, value.id)
        value.credit_held = Decimal(0)
    value.status = "cancelled"
    await s.flush()
    return {"reservation": public(value)}


async def complete(s, user_id, reservation_id):
    value = await owned(s, Reservation, reservation_id, user_id, True)
    if value.status != "reserved":
        fail("INVALID_RESERVATION_STATE")
    estimate = value.estimate_snapshot
    use_credit = value.credit_held > 0
    if use_credit:
        credit = await account(s, user_id)
        credit.held_amount -= value.credit_held
        credit.outstanding_amount += Decimal(estimate["total_fee"])
        credit.version += 1
        ledger(s, user_id, "settle", value.credit_held, value.id)
        value.credit_held = Decimal(0)
    value.status = "completed"
    session = ChargingSession(
        id=uuid4().hex,
        reservation_id=value.id,
        user_id=user_id,
        energy_kwh=value.energy_kwh,
        meter_intervals=estimate["intervals"],
        simulated=True,
    )
    s.add(session)
    await s.flush()
    order = ChargingOrder(
        id=uuid4().hex,
        user_id=user_id,
        session_id=session.id,
        energy_fee=Decimal(estimate["energy_fee"]),
        service_fee=Decimal(estimate["service_fee"]),
        total_fee=Decimal(estimate["total_fee"]),
        credit_charged=use_credit,
        status="unpaid",
        simulated=True,
    )
    s.add(order)
    await s.flush()
    return {"order": public(order), "simulation_note": "虚拟时钟模拟完成，不连接真实充电桩"}


async def pay(s, user_id, order_id):
    order = await owned(s, ChargingOrder, order_id, user_id, True)
    if order.status != "unpaid":
        fail("INVALID_PAYMENT_STATE")
    if order.credit_charged:
        credit = await account(s, user_id)
        credit.outstanding_amount -= order.total_fee
        credit.version += 1
        ledger(s, user_id, "repay", order.total_fee, order.id)
    order.status = "paid"
    payment = PaymentRecord(
        id=uuid4().hex,
        user_id=user_id,
        order_id=order.id,
        amount=order.total_fee,
        status="simulated_paid",
        simulated=True,
    )
    s.add(payment)
    await s.flush()
    return {"payment": public(payment), "order": public(order)}


async def refund(s, user_id, order_id, data):
    order = await owned(s, ChargingOrder, order_id, user_id, True)
    if order.status != "paid":
        fail("REFUND_REQUIRES_PAID_ORDER")
    if (
        await s.execute(select(RefundRequest.id).where(RefundRequest.order_id == order_id))
    ).first():
        fail("REFUND_ALREADY_REQUESTED")
    value = RefundRequest(
        id=uuid4().hex,
        user_id=user_id,
        order_id=order.id,
        amount=order.total_fee,
        reason=data.reason,
        status="requested",
        simulated=True,
    )
    s.add(value)
    await s.flush()
    return {"refund": public(value), "note": "申请待处理，没有实际资金流转或余额调整"}


async def ticket(s, user_id, order_id, data):
    await owned(s, ChargingOrder, order_id, user_id)
    value = SupportTicket(
        id=uuid4().hex,
        user_id=user_id,
        order_id=order_id,
        category=data.category,
        description=data.description,
        status="open",
        simulated=True,
    )
    s.add(value)
    await s.flush()
    return {"ticket": public(value)}
