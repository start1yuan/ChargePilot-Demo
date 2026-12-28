from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from backend.app.domain.pricing import estimate_cost
from scripts.seed_business_data import DEMO_PASSWORD


def headers(client, username="demo", key=None):
    response = client.post(
        "/api/auth/login", json={"username": username, "password": DEMO_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {
        "Authorization": "Bearer " + response.json()["access_token"],
        "Idempotency-Key": key or uuid4().hex,
    }


def reserve_body(**kwargs):
    return {
        "pile_id": "sim-station-01:dc",
        "starts_at": (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0).isoformat(),
        "energy_kwh": "20",
        "use_credit": True,
        "confirmed": True,
        **kwargs,
    }


def test_time_of_use_midnight_and_decimal_rounding():
    tariff = {
        "version": "test",
        "timezone": "Asia/Shanghai",
        "service_fee_per_kwh": "0.20",
        "windows": [
            {"start_minute": 0, "end_minute": 420, "price": "0.45"},
            {"start_minute": 420, "end_minute": 1380, "price": "0.75"},
            {"start_minute": 1380, "end_minute": 1440, "price": "0.45"},
        ],
    }
    result = estimate_cost("2", "1", datetime.fromisoformat("2026-01-01T22:30:00+08:00"), tariff)
    assert result["total_fee"] == "1.46"
    assert len(result["intervals"]) == 3
    assert sum(Decimal(i["energy_kwh"]) for i in result["intervals"]) == Decimal(2)
    assert result["duration_seconds"] == 7200
    with pytest.raises(ValueError):
        estimate_cost("NaN", 1, datetime.now(UTC), tariff)


def test_auth_registration_and_role_injection(client):
    response = client.post(
        "/api/auth/register", json={"username": "new_user", "password": "Good-Demo-Pass!"}
    )
    assert response.status_code == 201
    assert response.json()["user"]["role"] == "user"
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "attacker", "password": "Good-Demo-Pass!", "role": "admin"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/login", json={"username": "demo", "password": "invalid-pass"}
        ).status_code
        == 401
    )
    assert client.get("/api/me/credit").status_code == 401
    assert (
        client.get("/api/me/credit", headers={"Authorization": "Bearer invalid"}).status_code == 401
    )


def test_credit_hold_settlement_payment_and_replay(client):
    h = headers(client)
    body = reserve_body()
    result = client.post("/api/reservations", json=body, headers=h)
    assert result.status_code == 200, result.text
    original = result.json()
    rid = original["reservation"]["id"]
    total = Decimal(original["estimate"]["total_fee"])
    for _ in range(10):
        assert (
            client.post("/api/reservations", json=body, headers=h).json()["reservation"]["id"]
            == rid
        )
    assert (
        len(client.get("/api/me/reservations", headers=h).json()["items"]) == 2
    )  # includes fault fixture
    state = client.get("/api/me/credit", headers=h).json()
    assert Decimal(state["held_amount"]) == total and Decimal(state["outstanding_amount"]) == 0
    assert Decimal(state["available_amount"]) == 300 - total
    finish_h = {**h, "Idempotency-Key": uuid4().hex}
    r = client.post(f"/api/reservations/{rid}/complete", headers=finish_h, json={"confirmed": True})
    assert r.status_code == 200, r.text
    order = r.json()["order"]
    assert (
        client.post(
            f"/api/reservations/{rid}/complete", headers=finish_h, json={"confirmed": True}
        ).json()["order"]["id"]
        == order["id"]
    )
    state = client.get("/api/me/credit", headers=h).json()
    assert Decimal(state["held_amount"]) == 0 and Decimal(state["outstanding_amount"]) == total
    assert Decimal(state["available_amount"]) == 300 - total
    pay_h = {**h, "Idempotency-Key": uuid4().hex}
    payment_url = f"/api/bills/{order['id']}/payments"
    r = client.post(payment_url, headers=pay_h, json={"confirmed": True})
    assert r.status_code == 200
    for _ in range(10):
        assert (
            client.post(payment_url, headers=pay_h, json={"confirmed": True}).json()["payment"][
                "id"
            ]
            == r.json()["payment"]["id"]
        )
    assert (
        client.post(
            payment_url, headers={**h, "Idempotency-Key": uuid4().hex}, json={"confirmed": True}
        ).status_code
        == 409
    )
    assert Decimal(client.get("/api/me/credit", headers=h).json()["available_amount"]) == 300
    refund_url = f"/api/bills/{order['id']}/refunds"
    assert (
        client.post(
            refund_url,
            headers={**h, "Idempotency-Key": uuid4().hex},
            json={"confirmed": True, "reason": "模拟售后申请"},
        ).status_code
        == 200
    )
    assert Decimal(client.get("/api/me/credit", headers=h).json()["available_amount"]) == 300
    assert len(client.get("/api/me/credit/ledger", headers=h).json()["items"]) == 3


def test_cancel_releases_credit_and_idempotency_hash_is_bound(client):
    h = headers(client)
    body = reserve_body()
    r = client.post("/api/reservations", json=body, headers=h)
    assert r.status_code == 200
    assert (
        client.post("/api/reservations", json={**body, "energy_kwh": "21"}, headers=h).status_code
        == 409
    )
    rid = r.json()["reservation"]["id"]
    ch = {**h, "Idempotency-Key": uuid4().hex}
    assert (
        client.post(
            f"/api/reservations/{rid}/cancel", headers=ch, json={"confirmed": True}
        ).status_code
        == 200
    )
    assert client.post(
        f"/api/reservations/{rid}/cancel", headers=ch, json={"confirmed": True}
    ).json()["idempotent_replay"]
    assert Decimal(client.get("/api/me/credit", headers=h).json()["held_amount"]) == 0


def test_resource_ownership_and_explicit_confirmation(client):
    demo, alice = headers(client), headers(client, "alice")
    assert client.get("/api/bills/sim-anomaly-bill", headers=alice).status_code == 404
    assert (
        client.post(
            "/api/bills/sim-anomaly-bill/tickets",
            headers=alice,
            json={"confirmed": True, "category": "billing", "description": "越权测试"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/reservations", headers=demo, json=reserve_body(confirmed=False)
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/reservations", headers=demo, json=reserve_body(user_id="sim-user-alice")
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/reservations",
            headers={"Authorization": demo["Authorization"]},
            json=reserve_body(),
        ).status_code
        == 422
    )
    analysis = client.get("/api/bills/sim-anomaly-bill", headers=demo).json()
    assert analysis["analysis"]["fee_components_match"] is False
    ticket_h = {**demo, "Idempotency-Key": uuid4().hex}
    t = client.post(
        "/api/bills/sim-anomaly-bill/tickets",
        headers=ticket_h,
        json={"confirmed": True, "category": "billing", "description": "分项费用不一致，请核查"},
    )
    assert t.status_code == 200
    assert (
        client.post(
            "/api/bills/sim-anomaly-bill/tickets",
            headers=ticket_h,
            json={
                "confirmed": True,
                "category": "billing",
                "description": "分项费用不一致，请核查",
            },
        ).json()["ticket"]["id"]
        == t.json()["ticket"]["id"]
    )


def test_two_users_cannot_double_book_same_interval(client):
    body = reserve_body()
    users = [headers(client), headers(client, "alice")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda h: client.post("/api/reservations", headers=h, json=body), users)
        )
    assert sorted(r.status_code for r in responses) == [200, 409]


def test_insufficient_credit_rolls_back_every_business_change(client):
    h = headers(client)
    start = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=3, minute=0, second=0, microsecond=0
    )
    body = reserve_body(starts_at=start.isoformat(), energy_kwh="180")
    first = client.post("/api/reservations", headers=h, json=body)
    assert first.status_code == 200
    credit_before = client.get("/api/me/credit", headers=h).json()
    retry = client.post(
        "/api/reservations",
        headers={**h, "Idempotency-Key": uuid4().hex},
        json={**body, "pile_id": "sim-station-02:dc"},
    )
    assert retry.status_code == 409
    assert retry.json()["detail"]["code"] == "INSUFFICIENT_SIMULATED_CREDIT"
    assert client.get("/api/me/credit", headers=h).json() == credit_before
    assert len(client.get("/api/me/credit/ledger", headers=h).json()["items"]) == 1
    assert len(client.get("/api/me/reservations", headers=h).json()["items"]) == 2


def test_station_spatial_backup_is_explicit_and_soc_validation(client):
    r = client.get(
        "/api/stations",
        params={
            "source": "simulated",
            "lat": 39.9,
            "lon": 116.39,
            "radius_m": 1000,
            "page_size": 100,
        },
    )
    assert r.status_code == 200
    assert r.json()["spatial_backend"] == "haversine_sqlite_backup"
    assert all(v["simulated"] for v in r.json()["items"])
    assert r.json()["items"][0]["distance_m"] == 0
    assert client.get("/api/stations", params={"lat": 39.9}).status_code == 422
    body = {
        "pile_id": "sim-station-01:dc",
        "starts_at": datetime.now(UTC).isoformat(),
        "battery_capacity_kwh": "60",
        "current_soc": "0.2",
        "target_soc": "0.8",
        "efficiency": "0.9",
    }
    r = client.post("/api/plans/estimate", json=body)
    assert r.status_code == 200
    assert Decimal(r.json()["energy_kwh"]) == 40
    assert client.post("/api/plans/estimate", json={**body, "target_soc": "0.1"}).status_code == 422


def test_recommendations_respect_hard_budget_and_remain_simulated(client):
    body = {"energy_kwh": "20", "starts_at": datetime.now(UTC).isoformat(), "budget": "50"}
    result = client.post("/api/recommendations", json=body)
    assert result.status_code == 200, result.text
    items = result.json()["items"]
    assert len(items) == 3
    assert all(i["simulated"] and Decimal(i["total_fee"]) <= 50 for i in items)
    assert len({i["station_id"] for i in items}) == 3
    assert [i["score"] for i in items] == sorted(i["score"] for i in items)
    assert (
        client.post("/api/recommendations", json={**body, "budget": "0.01"}).json()["items"] == []
    )
    invalid = {
        "pile_id": "sim-station-01:ac",
        "energy_kwh": "200",
        "starts_at": datetime.now(UTC).isoformat(),
    }
    assert client.post("/api/plans/estimate", json=invalid).status_code == 422
