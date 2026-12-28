"""S1 source-aware public history and strictly separate simulated business state."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from backend.app.db.models import Base


class GeographyPoint(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw):
        return "geography(POINT,4326)"


class ImportBatch(Base):
    __tablename__ = "import_batches"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(100))
    config_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChargingStation(Base):
    __tablename__ = "charging_stations"
    __table_args__ = (
        UniqueConstraint("source", "source_id"),
        Index("ix_stations_location_gist", "location", postgresql_using="gist"),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(100), index=True)
    import_batch_id: Mapped[str | None] = mapped_column(ForeignKey("import_batches.id"))
    display_name: Mapped[str] = mapped_column(String(200))
    geocoding: Mapped[str | None] = mapped_column(String(40))
    construction_site: Mapped[str | None] = mapped_column(String(100), index=True)
    station_total_power_kw: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    piles_num: Mapped[int | None] = mapped_column(Integer)
    dc_piles_num: Mapped[int | None] = mapped_column(Integer)
    ac_piles_num: Mapped[int | None] = mapped_column(Integer)
    charging_gun_num: Mapped[int | None] = mapped_column(Integer)
    dc_charging_gun_num: Mapped[int | None] = mapped_column(Integer)
    ac_charging_gun_num: Mapped[int | None] = mapped_column(Integer)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    location: Mapped[str | None] = mapped_column(GeographyPoint().with_variant(Text(), "sqlite"))
    coordinate_status: Mapped[str] = mapped_column(String(40))
    counts_inconsistent: Mapped[bool] = mapped_column(Boolean, default=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class ChargingPile(Base):
    __tablename__ = "charging_piles"
    __table_args__ = (UniqueConstraint("station_id", "source_pile_id"),)
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    station_id: Mapped[str] = mapped_column(ForeignKey("charging_stations.id"), index=True)
    source_pile_id: Mapped[str] = mapped_column(String(80))
    equipment_classification: Mapped[str | None] = mapped_column(String(30))
    observed_max_power_kw: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    status: Mapped[str] = mapped_column(String(30), default="unknown")
    status_source: Mapped[str] = mapped_column(String(60), default="historical_not_live")
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class HistoricalTransaction(Base):
    __tablename__ = "historical_transactions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    station_id: Mapped[str] = mapped_column(ForeignKey("charging_stations.id"), index=True)
    pile_id: Mapped[str] = mapped_column(ForeignKey("charging_piles.id"), index=True)
    source: Mapped[str] = mapped_column(String(100))
    source_file: Mapped[str] = mapped_column(String(120))
    source_row: Mapped[int] = mapped_column(Integer)
    source_sha256: Mapped[str] = mapped_column(String(64))
    import_batch_id: Mapped[str] = mapped_column(ForeignKey("import_batches.id"))
    transaction_date: Mapped[date] = mapped_column(Date, index=True)
    charge_start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    charge_end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    equipment_classification: Mapped[str | None] = mapped_column(String(30))
    rated_gun_power_kw: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    duration_min: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    total_elec_kwh: Mapped[Decimal] = mapped_column(Numeric(16, 4))
    total_elec_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_service_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    quality_flags: Mapped[list] = mapped_column(JSON)
    # There is deliberately no user_id: the source contains no user linkage.


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="user")
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class Vehicle(Base):
    __tablename__ = "vehicles"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    battery_capacity_kwh: Mapped[Decimal] = mapped_column(Numeric(10, 3))
    max_charge_kw: Mapped[Decimal] = mapped_column(Numeric(10, 3))
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class SimulatedHistoryLink(Base):
    __tablename__ = "simulated_history_links"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    transaction_id: Mapped[str] = mapped_column(
        ForeignKey("historical_transactions.id"), primary_key=True
    )
    mapping_source: Mapped[str] = mapped_column(String(60), default="seeded_assignment_v1")
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class TariffRule(Base):
    __tablename__ = "tariff_rules"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    station_id: Mapped[str] = mapped_column(ForeignKey("charging_stations.id"), unique=True)
    version: Mapped[str] = mapped_column(String(30))
    timezone: Mapped[str] = mapped_column(String(40), default="Asia/Shanghai")
    windows: Mapped[list] = mapped_column(JSON)
    service_fee_per_kwh: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class CreditAccount(Base):
    __tablename__ = "credit_accounts"
    __table_args__ = (
        CheckConstraint(
            "limit_amount>=0 AND held_amount>=0 AND outstanding_amount>=0 "
            "AND held_amount+outstanding_amount<=limit_amount",
            name="ck_credit_available",
        ),
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    held_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0))
    outstanding_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0))
    version: Mapped[int] = mapped_column(Integer, default=1)


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (CheckConstraint("ends_at>starts_at", name="ck_reservation_time"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    pile_id: Mapped[str] = mapped_column(ForeignKey("charging_piles.id"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    energy_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    estimated_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    credit_held: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0))
    tariff_snapshot: Mapped[dict] = mapped_column(JSON)
    estimate_snapshot: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), index=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class ChargingSession(Base):
    __tablename__ = "charging_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.id"), unique=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    energy_kwh: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    meter_intervals: Mapped[list] = mapped_column(JSON)
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class ChargingOrder(Base):
    __tablename__ = "charging_orders"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("charging_sessions.id"), unique=True)
    energy_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    service_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    total_fee: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    credit_charged: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class CreditLedger(Base):
    __tablename__ = "credit_ledger"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(30))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    business_id: Mapped[str] = mapped_column(String(64))
    operation_id: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaymentRecord(Base):
    __tablename__ = "payment_records"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    order_id: Mapped[str] = mapped_column(ForeignKey("charging_orders.id"), unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    status: Mapped[str] = mapped_column(String(30), default="simulated_paid")
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class RefundRequest(Base):
    __tablename__ = "refund_requests"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    order_id: Mapped[str] = mapped_column(ForeignKey("charging_orders.id"), unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    reason: Mapped[str] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(30), default="requested")
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("charging_orders.id"))
    category: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(30), default="open")
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("user_id", "kind", "request_key"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(40))
    request_key: Mapped[str] = mapped_column(String(100))
    args_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
