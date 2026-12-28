import argparse
import asyncio
import json

from backend.app.core.settings import Settings
from experiments.native_loop.budget import UsageLedger
from experiments.native_loop.gateway import DeepSeekGateway
from experiments.native_loop.loop import NativeAgentLoop
from experiments.native_loop.tools import fixture_registry


async def main():
    parser = argparse.ArgumentParser(description="S0 read-only native loop with real DeepSeek")
    parser.add_argument("goal", nargs="?", default="查询 fixture-01 电价，再计算 20kWh 的模拟费用")
    args = parser.parse_args()
    s = Settings()
    if not s.llm_configured:
        print("Set LLM_API_KEY or DEEPSEEK_API_KEY in .env; no request was made.")
        return 2
    ledger = UsageLedger(
        s.run_max_steps,
        s.token_budget,
        s.run_cost_budget_usd,
        s.llm_input_usd_per_million,
        s.llm_output_usd_per_million,
    )
    gateway = DeepSeekGateway(s, ledger)
    try:
        result = await NativeAgentLoop(gateway, fixture_registry(), s).run(args.goal)
        print(
            json.dumps(
                {
                    "mode": "real_model_simulated_fixture",
                    **result.public_dict(),
                    "usage": ledger.summary(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if result.status == "succeeded" else 1
    finally:
        await gateway.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
