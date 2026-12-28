"""Offline fault-injection worker. Only callable with an isolated test DB environment."""

import asyncio
import json
import os

from backend.app.agent.worker import serve
from backend.app.core.settings import Settings
from experiments.native_loop.gateway import Completion


class OfflineGateway:
    def __init__(self, settings, ledger):
        self.ledger = ledger

    async def complete(self, messages, **kwargs):
        self.ledger.record(
            model="offline_fault_test", input_tokens=10, output_tokens=5, elapsed_ms=1
        )
        return Completion(
            {
                "role": "assistant",
                "content": '{"intent":"charging","steps":["验证授权与模拟业务"]}',
            },
            10,
            5,
        )

    async def stream_completion(self, messages, *, tools, on_delta):
        self.ledger.record(
            model="offline_fault_test", input_tokens=10, output_tokens=5, elapsed_ms=1
        )
        if messages[-1]["role"] == "tool":
            observation = json.loads(messages[-1]["content"])
            text = "模拟操作已完成。" if observation["ok"] else "操作未执行，后端已安全拒绝。"
            await on_delta(text)
            return Completion({"role": "assistant", "content": text}, 10, 5)
        goal = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        calls = json.loads(goal)
        return Completion(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "test-call-" + str(i),
                        "type": "function",
                        "function": {"name": call["name"], "arguments": json.dumps(call["args"])},
                    }
                    for i, call in enumerate(calls)
                ],
            },
            10,
            5,
            "tool_calls",
        )

    async def close(self):
        pass


async def crash_after_commit(point, operation_id):
    target = os.getenv("TEST_CRASH_POINT", "after_business_commit")
    if point == target and (point != "after_model_persist" or operation_id == "model_0"):
        os._exit(73)


if __name__ == "__main__":
    url = os.environ["CHARGEPILOT_RECOVERY_TEST_DB"]
    if not url.startswith("sqlite+aiosqlite:///") or "recovery_test" not in url:
        raise SystemExit("An isolated recovery_test SQLite DB is required")
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=url,
        agent_lease_seconds=2,
        agent_poll_seconds=0.05,
        llm_api_key="",
        jwt_secret="test-only-signing-key-with-32-characters",
    )
    try:
        asyncio.run(
            serve(
                settings,
                OfflineGateway,
                crash_after_commit if os.getenv("TEST_CRASH_AFTER_COMMIT") == "1" else None,
            )
        )
    except KeyboardInterrupt:
        pass
