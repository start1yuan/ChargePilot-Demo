"""Separate local worker: uv run --locked python -m backend.app.agent.worker"""

import asyncio
import json
from types import SimpleNamespace

from backend.app.agent.runtime import Runtime
from backend.app.core.settings import ROOT, Settings
from backend.app.db.session import make_engine
from backend.app.knowledge import services as knowledge_services


async def serve(
    settings=None, gateway_factory=None, fault_hook=None, process_started_at=None, ready_hook=None
):
    config = settings or Settings()
    engine = make_engine(config)
    state = SimpleNamespace(engine=engine, settings=config)
    knowledge_services.attach(state)
    if gateway_factory:
        state.agent_gateway_factory = gateway_factory
    if fault_hook:
        state.agent_fault_hook = fault_hook
    runtime = Runtime(SimpleNamespace(state=state))
    runtime.process_started_at = process_started_at
    try:
        await runtime.open(force_worker=True)
        if ready_hook:
            ready_hook()
        monitor = asyncio.create_task(heartbeat(runtime))
        try:
            await asyncio.Event().wait()
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
    finally:
        await runtime.close()
        await knowledge_services.close(state)
        await engine.dispose()


async def heartbeat(runtime):
    folder = ROOT / ".runtime"
    folder.mkdir(exist_ok=True)
    while True:
        if runtime.last_poll and runtime.poller and not runtime.poller.done():
            path = folder / ("worker_heartbeat_" + runtime.owner + ".tmp")
            path.write_text(json.dumps({"timestamp": runtime.last_poll, "mode": "S3_lease_worker"}))
            path.replace(folder / "worker_heartbeat.json")
        await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
