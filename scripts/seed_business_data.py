"""Seed strictly separate simulated resources; never assign fake coordinates to public stations."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from backend.app.core.security import hash_password
from backend.app.core.settings import Settings
from backend.app.db.business import (
    ChargingOrder,
    ChargingPile,
    ChargingSession,
    ChargingStation,
    CreditAccount,
    HistoricalTransaction,
    Reservation,
    SimulatedHistoryLink,
    TariffRule,
    User,
    Vehicle,
)
from backend.app.db.session import make_engine
from backend.app.domain.service import transaction

DEMO_PASSWORD = "ChargePilot-Demo-2026!"


async def seed(engine):
    async with transaction(engine) as s:
        for name in ("demo", "alice"):
            uid = "sim-user-" + name
            if await s.get(User, uid) is None:
                s.add(
                    User(
                        id=uid,
                        username=name,
                        password_hash=hash_password(DEMO_PASSWORD),
                        role="user",
                        simulated=True,
                    )
                )
                await s.flush()
                s.add(
                    CreditAccount(
                        user_id=uid,
                        limit_amount=Decimal("300"),
                        held_amount=Decimal(0),
                        outstanding_amount=Decimal(0),
                        version=1,
                    )
                )
                s.add(
                    Vehicle(
                        id="sim-vehicle-" + name,
                        user_id=uid,
                        battery_capacity_kwh=Decimal(60),
                        max_charge_kw=Decimal(100),
                        simulated=True,
                    )
                )
        source_ids = (
            await s.scalars(
                select(HistoricalTransaction.id).order_by(HistoricalTransaction.id).limit(20)
            )
        ).all()
        for index, name in enumerate(("demo", "alice")):
            for tid in source_ids[index * 10 : (index + 1) * 10]:
                identity = {"user_id": "sim-user-" + name, "transaction_id": tid}
                if await s.get(SimulatedHistoryLink, identity) is None:
                    s.add(
                        SimulatedHistoryLink(
                            **identity, mapping_source="seeded_assignment_v1", simulated=True
                        )
                    )
        for i in range(12):
            sid = f"sim-station-{i + 1:02}"
            if await s.get(ChargingStation, sid) is not None:
                continue
            lat = Decimal("39.9000000") + Decimal(i % 3) * Decimal("0.0075")
            lon = Decimal("116.3900000") + Decimal(i // 3) * Decimal("0.008")
            s.add(
                ChargingStation(
                    id=sid,
                    source_id=sid,
                    source="seeded_simulator_v1",
                    import_batch_id=None,
                    display_name=f"演示·绿能{i + 1:02}号站",
                    geocoding=None,
                    construction_site="模拟公共停车场",
                    station_total_power_kw=Decimal(127),
                    piles_num=2,
                    dc_piles_num=1,
                    ac_piles_num=1,
                    charging_gun_num=2,
                    dc_charging_gun_num=1,
                    ac_charging_gun_num=1,
                    latitude=lat,
                    longitude=lon,
                    location=f"SRID=4326;POINT({lon} {lat})",
                    coordinate_status="simulated_wgs84",
                    counts_inconsistent=False,
                    simulated=True,
                )
            )
            await s.flush()
            for kind, power in (("dc", 120), ("ac", 7)):
                s.add(
                    ChargingPile(
                        id=sid + ":" + kind,
                        station_id=sid,
                        source_pile_id="virtual-" + kind,
                        equipment_classification="直流设备" if kind == "dc" else "交流设备",
                        observed_max_power_kw=Decimal(power),
                        status="offline" if i == 11 else "available",
                        status_source="seeded_simulator_v1",
                        simulated=True,
                    )
                )
            s.add(
                TariffRule(
                    id="tariff-" + sid,
                    station_id=sid,
                    version="sim-tou-v1",
                    timezone="Asia/Shanghai",
                    windows=[
                        {"start_minute": 0, "end_minute": 420, "price": "0.45"},
                        {"start_minute": 420, "end_minute": 600, "price": "0.75"},
                        {"start_minute": 600, "end_minute": 780, "price": "1.10"},
                        {"start_minute": 780, "end_minute": 1020, "price": "0.75"},
                        {"start_minute": 1020, "end_minute": 1320, "price": "1.10"},
                        {"start_minute": 1320, "end_minute": 1380, "price": "0.75"},
                        {"start_minute": 1380, "end_minute": 1440, "price": "0.45"},
                    ],
                    service_fee_per_kwh=Decimal("0.20") + Decimal(i % 3) * Decimal("0.02"),
                    simulated=True,
                )
            )
        await s.flush()
        if await s.get(ChargingOrder, "sim-anomaly-bill") is None:
            start = datetime.now(UTC) - timedelta(days=1)
            s.add(
                Reservation(
                    id="sim-anomaly-reservation",
                    user_id="sim-user-demo",
                    pile_id="sim-station-01:dc",
                    starts_at=start,
                    ends_at=start + timedelta(minutes=30),
                    energy_kwh=Decimal(10),
                    estimated_total=Decimal(12),
                    credit_held=Decimal(0),
                    tariff_snapshot={"source": "fault_fixture"},
                    estimate_snapshot={},
                    status="completed",
                    simulated=True,
                )
            )
            await s.flush()
            s.add(
                ChargingSession(
                    id="sim-anomaly-session",
                    reservation_id="sim-anomaly-reservation",
                    user_id="sim-user-demo",
                    energy_kwh=Decimal(10),
                    meter_intervals=[
                        {
                            "source": "simulated_fault_fixture",
                            "note": "故意构造账单分项不一致用于诊断演示",
                        }
                    ],
                    simulated=True,
                )
            )
            await s.flush()
            s.add(
                ChargingOrder(
                    id="sim-anomaly-bill",
                    user_id="sim-user-demo",
                    session_id="sim-anomaly-session",
                    energy_fee=Decimal(10),
                    service_fee=Decimal(2),
                    total_fee=Decimal(16),
                    credit_charged=False,
                    status="review_required",
                    simulated=True,
                )
            )


async def main():
    if not Settings().demo_mode:
        raise SystemExit("Refusing to seed when DEMO_MODE=false")
    engine = make_engine(Settings())
    try:
        await seed(engine)
        print(
            "Seeded demo/alice, 12 simulated stations, and one fault bill. Existing rows preserved."
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
