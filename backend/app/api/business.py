import asyncio
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

import jwt
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import decode_token, hash_password, issue_token, verify_password
from backend.app.db.business import (
    ChargingOrder,
    ChargingPile,
    ChargingSession,
    ChargingStation,
    CreditAccount,
    CreditLedger,
    GeographyPoint,
    HistoricalTransaction,
    ImportBatch,
    RefundRequest,
    Reservation,
    SimulatedHistoryLink,
    SupportTicket,
    TariffRule,
    User,
    Vehicle,
)
from backend.app.domain import service
from backend.app.domain.pricing import estimate_cost

router = APIRouter(prefix="/api")
bearer = HTTPBearer(auto_error=False)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Body):
    username: str = Field(pattern=r"^[a-zA-Z0-9_]{3,32}$")
    password: SecretStr = Field(min_length=8, max_length=128)


class Confirm(Body):
    confirmed: Literal[True]


class Reserve(Confirm):
    pile_id: str = Field(max_length=120)
    starts_at: datetime
    energy_kwh: Decimal = Field(gt=0, le=200, allow_inf_nan=False, decimal_places=4)
    use_credit: bool = False

    @field_validator("starts_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError("Timezone-aware datetime required")
        return value.astimezone(UTC)


class Plan(Body):
    pile_id: str = Field(max_length=120)
    starts_at: datetime
    energy_kwh: Decimal | None = Field(default=None, gt=0, le=200, allow_inf_nan=False)
    battery_capacity_kwh: Decimal | None = Field(default=None, gt=0, le=200, allow_inf_nan=False)
    current_soc: Decimal | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    target_soc: Decimal | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    efficiency: Decimal = Field(default=Decimal("0.9"), gt=0, le=1, allow_inf_nan=False)
    vehicle_max_power_kw: Decimal | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_plan(self):
        if self.starts_at.tzinfo is None:
            raise ValueError("Timezone-aware datetime required")
        if self.energy_kwh is None:
            if None in (self.battery_capacity_kwh, self.current_soc, self.target_soc):
                raise ValueError("Need grid energy, or battery capacity + current/target SOC")
            if self.target_soc <= self.current_soc:
                raise ValueError("Target SOC must exceed current SOC")
            self.energy_kwh = (
                self.battery_capacity_kwh * (self.target_soc - self.current_soc) / self.efficiency
            )
            if self.energy_kwh > 200:
                raise ValueError("Energy budget exceeded")
        return self


class Refund(Confirm):
    reason: str = Field(min_length=3, max_length=1000)


class Ticket(Confirm):
    category: Literal["billing", "equipment", "refund", "other"]
    description: str = Field(min_length=3, max_length=2000)


async def identity(
    request: Request, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
):
    if auth is None:
        service.fail("AUTH_REQUIRED", 401)
    try:
        subject = decode_token(
            auth.credentials, request.app.state.settings.jwt_secret.get_secret_value()
        )["sub"]
    except (jwt.InvalidTokenError, ValueError):
        service.fail("INVALID_TOKEN", 401)
    async with AsyncSession(request.app.state.engine) as s:
        user = await s.get(User, subject)
        if user is None:
            service.fail("INVALID_TOKEN", 401)
        return {"id": user.id, "username": user.username, "role": user.role, "simulated": True}


CurrentUser = Annotated[dict, Depends(identity)]


def auth_result(user, config):
    secret = config.jwt_secret.get_secret_value()
    if len(secret) < 32:
        service.fail("AUTH_NOT_CONFIGURED", 503)
    return {
        "access_token": issue_token(user.id, secret),
        "token_type": "bearer",
        "expires_in": 7200,
        "user": {"id": user.id, "username": user.username, "role": user.role, "simulated": True},
    }


@router.post("/auth/register", status_code=201)
async def register(body: Credentials, request: Request):
    encoded = await asyncio.to_thread(hash_password, body.password.get_secret_value())
    async with service.transaction(request.app.state.engine) as s:
        if (await s.execute(select(User.id).where(User.username == body.username.lower()))).first():
            service.fail("USERNAME_TAKEN", 409)
        user = User(
            id=uuid4().hex,
            username=body.username.lower(),
            password_hash=encoded,
            role="user",
            simulated=True,
        )
        s.add(user)
        await s.flush()
        s.add(
            CreditAccount(
                user_id=user.id,
                limit_amount=Decimal("300"),
                held_amount=Decimal(0),
                outstanding_amount=Decimal(0),
                version=1,
            )
        )
        return auth_result(user, request.app.state.settings)


@router.post("/auth/login")
async def login(body: Credentials, request: Request):
    async with AsyncSession(request.app.state.engine) as s:
        user = (
            await s.execute(select(User).where(User.username == body.username.lower()))
        ).scalar_one_or_none()
        valid = await asyncio.to_thread(
            verify_password,
            user.password_hash if user else hash_password("dummy-invalid-pass"),
            body.password.get_secret_value(),
        )
        if user is None or not valid:
            service.fail("INVALID_CREDENTIALS", 401)
        return auth_result(user, request.app.state.settings)


@router.get("/me")
async def me(user: CurrentUser):
    return user


@router.get("/data/summary")
async def summary(request: Request):
    async with AsyncSession(request.app.state.engine) as s:
        source = await s.scalar(
            select(func.count())
            .select_from(ChargingStation)
            .where(ChargingStation.simulated.is_(False))
        )
        sim = await s.scalar(
            select(func.count())
            .select_from(ChargingStation)
            .where(ChargingStation.simulated.is_(True))
        )
        history = await s.scalar(select(func.count()).select_from(HistoricalTransaction))
        span = (
            await s.execute(
                select(
                    func.min(HistoricalTransaction.transaction_date),
                    func.max(HistoricalTransaction.transaction_date),
                )
            )
        ).one()
        return {
            "public_stations": source,
            "simulated_stations": sim,
            "historical_transactions": history,
            "history_date_range": [str(v) if v else None for v in span],
            "source": "figshare:31952289:v2",
            "license": "CC BY 4.0",
            "public_coordinates": "anonymous_grid_only",
            "public_user_linkage": False,
            "import_batches": await s.scalar(select(func.count()).select_from(ImportBatch)),
        }


def haversine(lat1, lon1, lat2, lon2):
    a, b = math.radians(lat1), math.radians(lat2)
    d = (
        math.sin((b - a) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 6371008.8 * 2 * math.asin(min(1, math.sqrt(d)))


@router.get("/stations")
async def stations(
    request: Request,
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(20, ge=1, le=100),
    source: Literal["public", "simulated", "all"] = "public",
    q: str = Query("", max_length=100),
    charging_type: Literal["all", "dc", "ac"] = "all",
    min_power_kw: float = Query(0, ge=0, le=1000000),
    lat: float | None = Query(None, ge=-90, le=90),
    lon: float | None = Query(None, ge=-180, le=180),
    radius_m: float = Query(5000, gt=0, le=100000),
):
    if (lat is None) != (lon is None):
        service.fail("LAT_LON_REQUIRED_TOGETHER", 422)
    filters = [ChargingStation.station_total_power_kw >= min_power_kw]
    if source != "all":
        filters.append(ChargingStation.simulated.is_(source == "simulated"))
    if q:
        filters.append(ChargingStation.display_name.contains(q, autoescape=True))
    if charging_type != "all":
        filters.append(
            (
                ChargingStation.dc_charging_gun_num
                if charging_type == "dc"
                else ChargingStation.ac_charging_gun_num
            )
            > 0
        )
    engine = request.app.state.engine
    async with AsyncSession(engine) as s:
        backend = "none"
        if lat is not None and engine.dialect.name == "postgresql":
            center = cast(func.ST_SetSRID(func.ST_MakePoint(lon, lat), 4326), GeographyPoint())
            filters += [
                ChargingStation.location.is_not(None),
                func.ST_DWithin(ChargingStation.location, center, radius_m),
            ]
            distance = func.ST_Distance(ChargingStation.location, center).label("distance_m")
            stmt = (
                select(ChargingStation, distance)
                .where(*filters)
                .order_by(distance, ChargingStation.id)
            )
            total = await s.scalar(
                select(func.count()).select_from(ChargingStation).where(*filters)
            )
            values = [
                {**service.public(row[0]), "distance_m": round(row[1], 2)}
                for row in (await s.execute(stmt.offset((page - 1) * page_size).limit(page_size)))
            ]
            backend = "postgis_geography"
        elif lat is not None:
            records = (
                await s.scalars(
                    select(ChargingStation)
                    .where(*filters, ChargingStation.latitude.is_not(None))
                    .order_by(ChargingStation.id)
                )
            ).all()
            ranked = [
                {
                    **service.public(v),
                    "distance_m": round(
                        haversine(lat, lon, float(v.latitude), float(v.longitude)), 2
                    ),
                }
                for v in records
            ]
            ranked = sorted(
                (v for v in ranked if v["distance_m"] <= radius_m),
                key=lambda v: (v["distance_m"], v["id"]),
            )
            total, values = len(ranked), ranked[(page - 1) * page_size : page * page_size]
            backend = "haversine_sqlite_backup"
        else:
            total = await s.scalar(
                select(func.count()).select_from(ChargingStation).where(*filters)
            )
            values = [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(ChargingStation)
                        .where(*filters)
                        .order_by(ChargingStation.id)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                )
            ]
        return {
            "items": values,
            "total": total,
            "page": page,
            "page_size": page_size,
            "spatial_backend": backend,
            "distance_kind": "straight_line_not_driving",
            "coordinate_notice": "公开站点仅匿名网格；只有单独模拟站点具有演示坐标",
        }


@router.get("/stations/{station_id}")
async def station_details(station_id: str, request: Request):
    async with AsyncSession(request.app.state.engine) as s:
        station = await s.get(ChargingStation, station_id)
        if station is None:
            service.fail("STATION_NOT_FOUND", 404)
        piles = (
            await s.scalars(
                select(ChargingPile)
                .where(ChargingPile.station_id == station_id)
                .order_by(ChargingPile.id)
            )
        ).all()
        tariff = (
            await s.execute(select(TariffRule).where(TariffRule.station_id == station_id))
        ).scalar_one_or_none()
        return {
            "station": service.public(station),
            "piles": [service.public(v) for v in piles],
            "tariff": service.public(tariff) if tariff else None,
            "status_notice": "模拟资源显示模拟状态；公开历史桩不具有实时状态",
        }


@router.post("/plans/estimate")
async def estimate(body: Plan, request: Request):
    async with AsyncSession(request.app.state.engine) as s:
        pile = await s.get(ChargingPile, body.pile_id)
        if pile is None:
            service.fail("PILE_NOT_FOUND", 404)
        tariff = (
            await s.execute(select(TariffRule).where(TariffRule.station_id == pile.station_id))
        ).scalar_one_or_none()
        if tariff is None or not pile.simulated:
            service.fail("NO_SIMULATED_TARIFF_FOR_HISTORICAL_RESOURCE", 422)
        power = min(
            pile.observed_max_power_kw, body.vehicle_max_power_kw or pile.observed_max_power_kw
        )
        try:
            result = estimate_cost(
                body.energy_kwh,
                power,
                body.starts_at,
                {
                    "version": tariff.version,
                    "timezone": tariff.timezone,
                    "windows": tariff.windows,
                    "service_fee_per_kwh": str(tariff.service_fee_per_kwh),
                },
            )
        except ValueError:
            service.fail("PLAN_CONSTRAINT_VIOLATION", 422)
        result["battery_efficiency_assumption"] = (
            str(body.efficiency) if body.battery_capacity_kwh else None
        )
        return result


@router.get("/history")
async def history(
    request: Request,
    user: CurrentUser,
    station_id: str | None = None,
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(20, ge=1, le=100),
):
    filters = [HistoricalTransaction.station_id == station_id] if station_id else []
    async with AsyncSession(request.app.state.engine) as s:
        total = await s.scalar(
            select(func.count()).select_from(HistoricalTransaction).where(*filters)
        )
        records = (
            await s.scalars(
                select(HistoricalTransaction)
                .where(*filters)
                .order_by(HistoricalTransaction.charge_start_time.desc(), HistoricalTransaction.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        return {
            "items": [service.public(v) for v in records],
            "total": total,
            "ownership": "anonymous_public_history_not_current_user_orders",
            "simulated": False,
        }


@router.get("/history/{record_id}")
async def historical_bill(record_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        record = await s.get(HistoricalTransaction, record_id)
        if record is None:
            service.fail("HISTORICAL_TRANSACTION_NOT_FOUND", 404)
        return {
            "transaction": service.public(record),
            "analysis": {
                "fee_components_match": abs(
                    record.total_fee - record.total_elec_fee - record.total_service_fee
                )
                <= Decimal("0.01"),
                "average_electricity_price": str(
                    (record.total_elec_fee / record.total_elec_kwh).quantize(Decimal("0.0001"))
                ),
                "quality_flags": record.quality_flags,
                "conclusion": "来源历史费用；缺少分时电量与费率版本，"
                "不能还原精确分时账单或推断用户欠款",
            },
        }


@router.get("/me/history")
async def simulated_history(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        records = (
            await s.scalars(
                select(HistoricalTransaction)
                .join(
                    SimulatedHistoryLink,
                    SimulatedHistoryLink.transaction_id == HistoricalTransaction.id,
                )
                .where(SimulatedHistoryLink.user_id == user["id"])
                .order_by(HistoricalTransaction.id)
                .limit(100)
            )
        ).all()
        return {
            "items": [service.public(v) for v in records],
            "total": len(records),
            "mapping_simulated": True,
            "mapping_source": "seeded_assignment_v1",
            "notice": "模拟分配的公开历史样例，不代表用户真实充电历史",
        }


@router.get("/me/credit")
async def credit(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        value = await s.get(CreditAccount, user["id"])
        return service.credit_state(value)


@router.get("/me/credit/ledger")
async def credit_ledger(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(CreditLedger)
                        .where(CreditLedger.user_id == user["id"])
                        .order_by(CreditLedger.created_at.desc())
                        .limit(100)
                    )
                )
            ]
        }


@router.get("/me/vehicles")
async def vehicles(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (await s.scalars(select(Vehicle).where(Vehicle.user_id == user["id"])))
            ]
        }


@router.get("/me/reservations")
async def reservations(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(Reservation)
                        .where(Reservation.user_id == user["id"])
                        .order_by(Reservation.starts_at.desc())
                        .limit(100)
                    )
                )
            ]
        }


@router.get("/me/bills")
async def bills(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(ChargingOrder)
                        .where(ChargingOrder.user_id == user["id"])
                        .order_by(ChargingOrder.created_at.desc())
                        .limit(100)
                    )
                )
            ]
        }


@router.get("/bills/{order_id}")
async def bill(order_id: str, request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        order = await service.owned(s, ChargingOrder, order_id, user["id"])
        session = await s.get(ChargingSession, order.session_id)
        return {
            "order": service.public(order),
            "session": service.public(session),
            "analysis": {
                "fee_components_match": order.energy_fee + order.service_fee == order.total_fee,
                "source": "simulated_meter_intervals",
                "status": order.status,
            },
        }


def key_header(idempotency_key: Annotated[str, Header(min_length=8, max_length=100)]):
    return idempotency_key


Key = Annotated[str, Depends(key_header)]


async def write(request, user, key, kind, args, callback):
    if not request.app.state.settings.demo_mode:
        service.fail("SIMULATOR_DISABLED", 403)
    return await service.mutate(request.app.state.engine, user["id"], kind, key, args, callback)


@router.post("/reservations")
async def reserve(body: Reserve, request: Request, user: CurrentUser, key: Key):
    return await write(
        request,
        user,
        key,
        "reserve",
        body.model_dump(mode="json"),
        lambda s: service.reserve(s, user["id"], body),
    )


@router.post("/reservations/{reservation_id}/cancel")
async def cancel(reservation_id: str, body: Confirm, request: Request, user: CurrentUser, key: Key):
    return await write(
        request,
        user,
        key,
        "cancel",
        {"id": reservation_id},
        lambda s: service.cancel(s, user["id"], reservation_id),
    )


@router.post("/reservations/{reservation_id}/complete")
async def complete(
    reservation_id: str, body: Confirm, request: Request, user: CurrentUser, key: Key
):
    return await write(
        request,
        user,
        key,
        "complete",
        {"id": reservation_id},
        lambda s: service.complete(s, user["id"], reservation_id),
    )


@router.post("/bills/{order_id}/payments")
async def pay(order_id: str, body: Confirm, request: Request, user: CurrentUser, key: Key):
    return await write(
        request, user, key, "pay", {"id": order_id}, lambda s: service.pay(s, user["id"], order_id)
    )


@router.post("/bills/{order_id}/refunds")
async def refund(order_id: str, body: Refund, request: Request, user: CurrentUser, key: Key):
    return await write(
        request,
        user,
        key,
        "refund",
        {"id": order_id, **body.model_dump(mode="json")},
        lambda s: service.refund(s, user["id"], order_id, body),
    )


@router.post("/bills/{order_id}/tickets")
async def ticket(order_id: str, body: Ticket, request: Request, user: CurrentUser, key: Key):
    return await write(
        request,
        user,
        key,
        "ticket",
        {"id": order_id, **body.model_dump(mode="json")},
        lambda s: service.ticket(s, user["id"], order_id, body),
    )


@router.get("/me/tickets")
async def tickets(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(SupportTicket).where(SupportTicket.user_id == user["id"]).limit(100)
                    )
                )
            ]
        }


@router.get("/me/refunds")
async def refunds(request: Request, user: CurrentUser):
    async with AsyncSession(request.app.state.engine) as s:
        return {
            "items": [
                service.public(v)
                for v in (
                    await s.scalars(
                        select(RefundRequest).where(RefundRequest.user_id == user["id"]).limit(100)
                    )
                )
            ]
        }
