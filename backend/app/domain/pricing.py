from datetime import UTC, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

CENT = Decimal("0.01")


def money(value):
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def estimate_cost(energy_kwh, power_kw, starts_at, tariff):
    energy, power = Decimal(str(energy_kwh)), Decimal(str(power_kw))
    if not energy.is_finite() or not power.is_finite() or not (0 < energy <= 200 and power > 0):
        raise ValueError("Invalid energy or power")
    if starts_at.tzinfo is None:
        raise ValueError("Timezone-aware start time required")
    zone = ZoneInfo(tariff["timezone"])
    windows = sorted(tariff["windows"], key=lambda w: w["start_minute"])
    cursor = 0
    for w in windows:
        if w["start_minute"] != cursor or w["end_minute"] <= cursor:
            raise ValueError("Tariff windows must cover a full local day without gaps")
        if Decimal(str(w["price"])) < 0:
            raise ValueError("Tariff price must not be negative")
        cursor = w["end_minute"]
    if cursor != 1440:
        raise ValueError("Tariff windows must cover a full local day")
    seconds = int((energy / power * 3600).to_integral_value(rounding=ROUND_CEILING))
    if seconds <= 0 or seconds > 86400:
        raise ValueError("Estimated session must last at most 24 hours")
    start = starts_at.astimezone(UTC)
    end = start + timedelta(seconds=seconds)
    current, remaining, intervals = start, energy, []
    while current < end:
        local = current.astimezone(zone)
        minute = local.hour * 60 + local.minute
        window = next(w for w in windows if w["start_minute"] <= minute < w["end_minute"])
        boundary = datetime.combine(local.date(), time.min, zone) + timedelta(
            minutes=window["end_minute"]
        )
        until = min(end, boundary.astimezone(UTC))
        segment_seconds = Decimal(str((until - current).total_seconds()))
        amount = remaining if until == end else energy * segment_seconds / Decimal(seconds)
        fee = money(amount * Decimal(str(window["price"])))
        intervals.append(
            {
                "starts_at": current.isoformat(),
                "ends_at": until.isoformat(),
                "energy_kwh": str(amount),
                "price_per_kwh": str(window["price"]),
                "energy_fee": str(fee),
            }
        )
        remaining -= amount
        current = until
    energy_fee = sum((Decimal(i["energy_fee"]) for i in intervals), Decimal(0))
    service_fee = money(energy * Decimal(str(tariff["service_fee_per_kwh"])))
    return {
        "energy_kwh": str(energy),
        "power_kw": str(power),
        "duration_seconds": seconds,
        "starts_at": start.isoformat(),
        "ends_at": end.isoformat(),
        "energy_fee": str(energy_fee),
        "service_fee": str(service_fee),
        "total_fee": str(energy_fee + service_fee),
        "currency": "CNY",
        "tariff_version": tariff["version"],
        "timezone": tariff["timezone"],
        "intervals": intervals,
        "simulated": True,
        "assumption": "恒功率近似；输入为电网电量；逐分时区间电费四舍五入到分，"
        "服务费单独舍入；不代表实际充电速度",
    }
