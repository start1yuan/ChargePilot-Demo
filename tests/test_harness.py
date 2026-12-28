import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app.core.settings import ROOT, Settings
from backend.app.db.models import Base
from backend.app.db.session import make_engine
from backend.app.main import create_app
from scripts.seed_business_data import seed
from tests.recovery_worker import OfflineGateway
from tests.test_business import headers


@pytest.fixture
def external(tmp_path):
    path = tmp_path / "recovery_test.db"
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{path.as_posix()}",
        agent_worker_mode="external",
        jwt_secret="test-only-signing-key-with-32-characters",
    )

    async def init():
        engine = make_engine(settings)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await seed(engine)
        await engine.dispose()

    asyncio.run(init())
    with TestClient(create_app(settings)) as client:
        yield client, path, settings


def run(client, h, name, args):
    sid = client.post("/api/conversations", headers=h, json={}).json()["id"]
    return client.post(
        "/api/runs",
        headers=h,
        json={
            "session_id": sid,
            "message": json.dumps([{"name": name, "args": args}]),
            "request_id": uuid4().hex,
        },
    ).json()["id"]


def wait_status(client, h, rid, states):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = client.get("/api/runs/" + rid, headers=h).json()
        if result["status"] in states:
            return result
        time.sleep(0.04)
    raise AssertionError(result)


def worker(settings, crash=False, point="after_business_commit"):
    return subprocess.Popen(
        [sys.executable, "-m", "tests.recovery_worker"],
        cwd=ROOT,
        env={
            **os.environ,
            "CHARGEPILOT_RECOVERY_TEST_DB": settings.database_url.get_secret_value(),
            "TEST_CRASH_AFTER_COMMIT": "1" if crash else "0",
            "TEST_CRASH_POINT": point,
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=8)


def proposal(client, h, rid):
    return client.get(f"/api/runs/{rid}/approvals", headers=h).json()["items"][-1]


def decide(client, h, item, decision="approve", **extra):
    return client.post(
        f"/api/approvals/{item['id']}/decision",
        headers=h,
        json={"decision": decision, "args_hash": item["args_hash"], **extra},
    )


def reserve_args():
    return {
        "pile_id": "sim-station-01:ac",
        "starts_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "energy_kwh": "10",
        "use_credit": True,
    }


def test_approval_binding_repeated_decisions_and_restart(external):
    client, path, settings = external
    h = headers(client)
    p = worker(settings)
    try:
        rid = run(client, h, "reserve_charger", reserve_args())
        wait_status(client, h, rid, {"waiting_approval", "failed"})
        item = proposal(client, h, rid)
        assert item["snapshot"]["simulated"]
        assert [
            v
            for v in client.get("/api/me/reservations", headers=h).json()["items"]
            if v["id"] != "sim-anomaly-reservation"
        ] == []
        assert decide(client, h, item, args_hash="0" * 64).status_code == 409
        assert decide(client, headers(client, "alice"), item).status_code == 404
        assert decide(client, h, item, unexpected_amount=1).status_code == 422
        stop(p)  # pending approval survives an actual process shutdown
        for _ in range(10):
            assert decide(client, h, item).status_code == 200
        p = worker(settings)
        final = wait_status(client, h, rid, {"succeeded", "failed"})
        assert final["status"] == "succeeded", final
        assert final["usage"]["calls"] == 3
        assert (
            len(
                [
                    v
                    for v in client.get("/api/me/reservations", headers=h).json()["items"]
                    if v["id"] != "sim-anomaly-reservation"
                ]
            )
            == 1
        )
        assert proposal(client, h, rid)["status"] == "executed"
        assert decide(client, h, item).json()["idempotent_replay"]
        with sqlite3.connect(path) as db:
            assert db.execute("select count(*) from tool_invocations").fetchone()[0] == 1
            assert db.execute("select count(*) from idempotency_records").fetchone()[0] == 1
    finally:
        stop(p)


@pytest.mark.parametrize("tool", ["reserve_charger", "create_simulated_payment"])
def test_hard_crash_after_business_commit_replays_without_duplicate(external, tool):
    client, path, settings = external
    h = headers(client)
    if tool == "create_simulated_payment":
        body = {**reserve_args(), "confirmed": True}
        value = client.post(
            "/api/reservations", headers={**h, "Idempotency-Key": uuid4().hex}, json=body
        ).json()
        rid0 = value["reservation"]["id"]
        bill = client.post(
            f"/api/reservations/{rid0}/complete",
            headers={**h, "Idempotency-Key": uuid4().hex},
            json={"confirmed": True},
        ).json()["order"]["id"]
        args = {"bill_id": bill}
    else:
        args = reserve_args()
    p = worker(settings, crash=True)
    p2 = None
    try:
        rid = run(client, h, tool, args)
        wait_status(client, h, rid, {"waiting_approval", "failed"})
        assert decide(client, h, proposal(client, h, rid)).status_code == 200
        assert p.wait(timeout=12) == 73
        # Authoritative receipt is visible BEFORE invocation result/checkpoint recovery.
        receipt = client.get(f"/api/runs/{rid}/outcome", headers=h).json()
        assert receipt["committed_operations"] == 1
        assert receipt["receipts"][0]["invocation_status"] == "prepared"
        op = receipt["receipts"][0]["operation_id"]
        assert (
            client.get(f"/api/operations/{op}", headers=h).json()["business_status"] == "committed"
        )
        # This verifies the deliberately lost tool result after the real DB commit.
        with sqlite3.connect(path) as db:
            assert db.execute("select result from tool_invocations").fetchone()[0] is None
            assert db.execute("select status from approvals").fetchone()[0] == "executed"
            count = db.execute(
                "select count(*) from reservations WHERE id != 'sim-anomaly-reservation'"
                if tool == "reserve_charger"
                else "select count(*) from payment_records"
            ).fetchone()[0]
            assert count == 1
        p2 = worker(settings)
        final = wait_status(client, h, rid, {"succeeded", "failed"})
        assert final["status"] == "succeeded", final
        assert final["usage"]["calls"] == 3
        with sqlite3.connect(path) as db:
            assert (
                db.execute(
                    "select count(*) from reservations WHERE id != 'sim-anomaly-reservation'"
                    if tool == "reserve_charger"
                    else "select count(*) from payment_records"
                ).fetchone()[0]
                == 1
            )
            assert (
                json.loads(db.execute("select result from tool_invocations").fetchone()[0])["data"][
                    "idempotent_replay"
                ]
                is True
            )
            assert (
                db.execute("select lease_version from agent_runs where id=?", (rid,)).fetchone()[0]
                >= 3
            )
    finally:
        stop(p)
        if p2:
            stop(p2)


@pytest.mark.parametrize("mode", ["reject", "expired", "changed", "cancel"])
def test_unapproved_or_stale_operations_have_zero_side_effects(external, mode):
    client, path, settings = external
    h = headers(client)
    p = worker(settings)
    try:
        rid = run(client, h, "reserve_charger", reserve_args())
        wait_status(client, h, rid, {"waiting_approval", "failed"})
        item = proposal(client, h, rid)
        if mode == "expired":
            with sqlite3.connect(path) as db:
                db.execute("update approvals set expires_at=0")
            assert decide(client, h, item).status_code == 410
        elif mode == "changed":
            with sqlite3.connect(path) as db:
                db.execute("update tariff_rules set version='changed-after-proposal'")
            assert decide(client, h, item).status_code == 200
        elif mode == "cancel":
            assert client.post(f"/api/runs/{rid}/cancel", headers=h).status_code == 200
        else:
            assert decide(client, h, item, "reject").status_code == 200
        final = wait_status(client, h, rid, {"succeeded", "failed", "cancelled"})
        assert final["status"] != "failed", final
        assert [
            v
            for v in client.get("/api/me/reservations", headers=h).json()["items"]
            if v["id"] != "sim-anomaly-reservation"
        ] == []
        assert client.get("/api/me/credit", headers=h).json()["held_amount"] == "0.00"
    finally:
        stop(p)


@pytest.mark.parametrize("tool", ["cancel_reservation", "create_support_ticket"])
def test_remaining_write_tools_call_domain_services_after_approval(client, tool):
    client.app.state.agent_gateway_factory = OfflineGateway
    h = headers(client)
    if tool == "cancel_reservation":
        value = client.post(
            "/api/reservations",
            headers={**h, "Idempotency-Key": uuid4().hex},
            json={**reserve_args(), "confirmed": True},
        ).json()
        args = {"reservation_id": value["reservation"]["id"]}
    else:
        args = {
            "bill_id": "sim-anomaly-bill",
            "category": "billing",
            "description": "测试账单分项不一致",
        }
    rid = run(client, h, tool, args)
    assert (
        wait_status(client, h, rid, {"waiting_approval", "failed"})["status"] == "waiting_approval"
    )
    item = proposal(client, h, rid)
    assert decide(client, h, item).status_code == 200
    assert wait_status(client, h, rid, {"succeeded", "failed"})["status"] == "succeeded"
    assert proposal(client, h, rid)["status"] == "executed"
    if tool == "cancel_reservation":
        assert client.get("/api/me/credit", headers=h).json()["held_amount"] == "0.00"
    else:
        assert len(client.get("/api/me/tickets", headers=h).json()["items"]) == 1


@pytest.mark.parametrize("second_decision", ["approve", "reject"])
def test_each_write_has_separate_approval_and_no_future_blanket_consent(client, second_decision):
    client.app.state.agent_gateway_factory = OfflineGateway
    h = headers(client)
    sid = client.post("/api/conversations", headers=h, json={}).json()["id"]
    call = {
        "name": "create_support_ticket",
        "args": {
            "bill_id": "sim-anomaly-bill",
            "category": "billing",
            "description": "每个工单单独确认",
        },
    }
    rid = client.post(
        "/api/runs",
        headers=h,
        json={"session_id": sid, "message": json.dumps([call, call]), "request_id": uuid4().hex},
    ).json()["id"]
    wait_status(client, h, rid, {"waiting_approval", "failed"})
    first = proposal(client, h, rid)
    assert decide(client, h, first).status_code == 200
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        all_items = client.get(f"/api/runs/{rid}/approvals", headers=h).json()["items"]
        second = next((v for v in all_items if v["id"] != first["id"]), None)
        if second:
            break
        time.sleep(0.02)
    assert second and second["status"] == "pending"
    assert len(client.get("/api/me/tickets", headers=h).json()["items"]) == 1
    assert decide(client, h, second, second_decision).status_code == 200
    assert wait_status(client, h, rid, {"succeeded", "failed"})["status"] == "succeeded"
    assert len(client.get("/api/me/tickets", headers=h).json()["items"]) == (
        2 if second_decision == "approve" else 1
    )


def test_pause_resume_preserves_usage_and_tool_state(client):
    class Slow(OfflineGateway):
        async def stream_completion(self, *args, **kwargs):
            await asyncio.sleep(0.15)
            return await super().stream_completion(*args, **kwargs)

    client.app.state.agent_gateway_factory = Slow
    h = headers(client)
    rid = run(client, h, "get_credit_balance", {})
    wait_status(client, h, rid, {"running"})
    assert client.post(f"/api/runs/{rid}/pause", headers=h).status_code == 200
    before = wait_status(client, h, rid, {"paused", "failed"})
    assert before["status"] == "paused", before
    assert client.post(f"/api/runs/{rid}/resume", headers=h).status_code == 200
    final = wait_status(client, h, rid, {"succeeded", "failed"})
    assert final["status"] == "succeeded", final
    assert final["usage"]["calls"] == 3  # model-response replay did not spend twice
    assert final["active_seconds"] < 5


def test_expired_worker_cannot_write_events_after_new_lease(external):
    from backend.app.agent.runtime import LeaseLost, Runtime

    client, path, _ = external
    h = headers(client)
    rid = run(client, h, "get_credit_balance", {})
    old = client.app.state.agent_runtime
    other = Runtime(client.app)
    v1 = client.portal.call(old.claim, rid)
    assert client.portal.call(other.claim, rid) is None
    with sqlite3.connect(path) as db:
        db.execute("update agent_runs set lease_until=0 where id=?", (rid,))
    v2 = client.portal.call(other.claim, rid)
    assert v2 == v1 + 1
    with pytest.raises(LeaseLost):
        client.portal.call(old.emit, rid, v1, "forged_old_worker", {})
    client.portal.call(other.emit, rid, v2, "current_worker", {})


def test_unknown_model_usage_after_crash_stops_further_spending(external):
    client, path, settings = external
    h = headers(client)
    rid = run(client, h, "get_credit_balance", {})
    with sqlite3.connect(path) as db:
        db.execute("update agent_runs set model_inflight=1 where id=?", (rid,))
    p = worker(settings)
    try:
        result = wait_status(client, h, rid, {"failed"})
        assert result["error_code"] == "UNKNOWN_MODEL_USAGE_AFTER_CRASH"
        assert result["usage"]["calls"] == 0
        with sqlite3.connect(path) as db:
            assert db.execute("select count(*) from model_responses").fetchone()[0] == 0
    finally:
        stop(p)


@pytest.mark.parametrize("point", ["after_model_persist", "before_tool", "before_final_persist"])
def test_other_checkpoint_crash_windows_do_not_repeat_model_calls(external, point):
    client, path, settings = external
    h = headers(client)
    p = worker(settings, crash=True, point=point)
    p2 = None
    try:
        rid = run(client, h, "get_credit_balance", {})
        assert p.wait(timeout=12) == 73
        p2 = worker(settings)
        final = wait_status(client, h, rid, {"succeeded", "failed"})
        assert final["status"] == "succeeded", final
        assert final["usage"]["calls"] == 3
        with sqlite3.connect(path) as db:
            assert db.execute("select count(*) from model_responses").fetchone()[0] == 3
            assert (
                db.execute("select count(*) from messages where role='assistant'").fetchone()[0]
                == 1
            )
    finally:
        stop(p)
        if p2:
            stop(p2)
