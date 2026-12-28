import asyncio
import json
import time
from uuid import uuid4

from experiments.native_loop.gateway import Completion
from tests.test_business import headers


class ScriptedGateway:
    def __init__(self, settings, ledger):
        self.ledger = ledger
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.ledger.record(model="offline_scripted", input_tokens=10, output_tokens=5, elapsed_ms=1)
        return Completion(
            {
                "role": "assistant",
                "content": json.dumps(
                    {"intent": "charging", "steps": ["查询模拟站点", "汇总真实工具结果"]}
                ),
            },
            10,
            5,
        )

    async def stream_completion(self, messages, *, tools, on_delta):
        self.ledger.record(model="offline_scripted", input_tokens=10, output_tokens=5, elapsed_ms=1)
        self.calls += 1
        if self.calls == 1:
            return Completion(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "search_stations",
                                "arguments": '{"source":"simulated"}',
                            },
                        }
                    ],
                },
                10,
                5,
                "tool_calls",
            )
        assert messages[-1]["role"] == "tool"
        assert "seeded_simulator_v1" in messages[-1]["content"]
        await on_delta("已查询到")
        await on_delta("独立模拟站点。")
        return Completion({"role": "assistant", "content": "已查询到独立模拟站点。"}, 10, 5)

    async def close(self):
        pass


def wait_done(client, run_id, h):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get("/api/runs/" + run_id, headers=h).json()
        if result["status"] in {"succeeded", "failed", "cancelled"}:
            return result
        time.sleep(0.01)
    raise AssertionError("Run did not reach terminal state")


def test_langgraph_tools_sse_replay_and_idempotency(client):
    client.app.state.agent_gateway_factory = ScriptedGateway
    h = headers(client)
    session = client.post("/api/conversations", headers=h, json={"title": "offline test"}).json()
    body = {"session_id": session["id"], "message": "查询模拟站点", "request_id": uuid4().hex}
    result = client.post("/api/runs", headers=h, json=body)
    assert result.status_code == 200, result.text
    run_id = result.json()["id"]
    assert client.post("/api/runs", headers=h, json=body).json()["id"] == run_id
    assert (
        client.post("/api/runs", headers=h, json={**body, "message": "different"}).status_code
        == 409
    )
    final = wait_done(client, run_id, h)
    assert final["status"] == "succeeded", final
    assert final["usage"]["calls"] == 3
    response = client.get(f"/api/runs/{run_id}/events", headers=h)
    assert response.headers["content-type"].startswith("text/event-stream")
    items = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    assert [v["seq"] for v in items] == list(range(1, len(items) + 1))
    assert items[-1]["type"] == "run_finished"
    assert any(v["type"] == "tool_finished" for v in items)
    assert "reasoning_content" not in response.text
    replay = client.get(f"/api/runs/{run_id}/events", headers={**h, "Last-Event-ID": "2"})
    assert all(int(line[4:]) > 2 for line in replay.text.splitlines() if line.startswith("id: "))
    messages = client.get(f"/api/conversations/{session['id']}/messages", headers=h).json()["items"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert [m["sequence"] for m in messages] == [1, 2]
    alice = headers(client, "alice")
    assert client.get(f"/api/runs/{run_id}", headers=alice).status_code == 404
    assert client.get(f"/api/runs/{run_id}/events", headers=alice).status_code == 404
    assert (
        client.get(f"/api/conversations/{session['id']}/messages", headers=alice).status_code == 404
    )


def test_cooperative_cancel_prevents_further_tools(client):
    class SlowGateway(ScriptedGateway):
        async def stream_completion(self, *args, **kwargs):
            await asyncio.sleep(0.15)
            return await super().stream_completion(*args, **kwargs)

    client.app.state.agent_gateway_factory = SlowGateway
    h = headers(client)
    sid = client.post("/api/conversations", headers=h, json={}).json()["id"]
    run_id = client.post(
        "/api/runs",
        headers=h,
        json={"session_id": sid, "message": "取消测试", "request_id": uuid4().hex},
    ).json()["id"]
    assert client.post(f"/api/runs/{run_id}/cancel", headers=h).status_code == 200
    assert wait_done(client, run_id, h)["status"] == "cancelled"
    stream = client.get(f"/api/runs/{run_id}/events", headers=h).text
    assert "tool_started" not in stream


def test_graph_budget_failure_does_not_loop_forever(client):
    class Failure(ScriptedGateway):
        async def complete(self, *args, **kwargs):
            raise RuntimeError("private provider request should not be logged")

    client.app.state.agent_gateway_factory = Failure
    h = headers(client)
    sid = client.post("/api/conversations", headers=h, json={}).json()["id"]
    body = {"session_id": sid, "message": "test failure", "request_id": uuid4().hex}
    run_id = client.post("/api/runs", headers=h, json=body).json()["id"]
    final = wait_done(client, run_id, h)
    assert final["status"] == "failed" and final["error_code"] == "RuntimeError"
    assert "private provider" not in client.get(f"/api/runs/{run_id}/events", headers=h).text
    assert (
        client.post(
            "/api/runs", headers=h, json={**body, "request_id": uuid4().hex, "user_id": "someone"}
        ).status_code
        == 422
    )
