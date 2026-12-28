import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path

from openai import AsyncOpenAI

from backend.app.core.settings import Settings
from experiments.native_loop.budget import UsageLedger, upper_token_estimate


def limited(fn):
    @wraps(fn)
    async def run(self, *args, **kwargs):
        async with self.slot():
            from backend.app.agent.performance import count, span
            from experiments.native_loop.retry import retry_delay, within_deadline

            retries = (
                self.settings.harness_model_retries if self.settings.feature("model_retry") else 0
            )
            for attempt in range(retries + 1):
                before = len(self.ledger.records)
                self.request_bound = None
                self.received_stream = False
                try:
                    return await fn(self, *args, **kwargs)
                except BaseException as exc:
                    delay = retry_delay(exc, attempt, self.settings.harness_retry_base_seconds)
                    safe = delay is not None and not self.received_stream
                    if len(self.ledger.records) > before and self.request_bound:
                        last = self.ledger.records[-1]
                        if not last["usage_available"]:
                            last.update(self.request_bound, retry_safe=safe)
                    if not safe or attempt >= retries or not within_deadline(self.ledger, delay):
                        raise
                    count("model_retries")
                    with span("model_retry_backoff"):
                        await asyncio.sleep(delay)

    return run


@dataclass
class Completion:
    message: dict
    input_tokens: int
    output_tokens: int
    finish_reason: str = "stop"
    metadata: dict = field(default_factory=dict)


def assistant_history(message) -> dict:
    """Preserve protocol-required reasoning only in memory; never emit it in events/logs."""
    raw = message.model_dump(exclude_none=True)
    return {
        k: v for k, v in raw.items() if k in {"role", "content", "tool_calls", "reasoning_content"}
    }


class DeepSeekGateway:
    def __init__(self, settings: Settings, ledger: UsageLedger, http_client=None, model_slots=None):
        if not settings.llm_configured:
            raise ValueError("LLM_API_KEY / DEEPSEEK_API_KEY is not configured")
        self.settings = settings
        self.ledger = ledger
        self.owns_http_client = http_client is None
        self.model_slots = model_slots
        self.spend_guard = None
        if settings.llm_authorization_id:
            from backend.app.agent.spending import SpendGuard

            self.spend_guard = SpendGuard(
                settings.llm_authorization_id,
                Path(settings.llm_budget_state_path) if settings.llm_budget_state_path else None,
            )
        self.client = AsyncOpenAI(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
            **({"http_client": http_client} if http_client else {}),
        )

    @asynccontextmanager
    async def slot(self):
        if self.model_slots is None:
            yield
        else:
            from backend.app.agent.performance import span

            with span("model_queue"):
                await self.model_slots.acquire()
            try:
                yield
            finally:
                self.model_slots.release()

    async def reserve(self, request, rates):
        upper = (
            upper_token_estimate(request) * rates[0] + request["max_tokens"] * rates[1]
        ) / 1_000_000
        self.request_bound = {
            "reserved_upper_cost_usd": str(upper),
            "reserved_upper_tokens": upper_token_estimate(request) + request["max_tokens"],
        }
        if self.spend_guard:
            return await self.spend_guard.reserve(request["model"], upper)

    async def settle(self, identity):
        if self.spend_guard and identity:
            await self.spend_guard.settle(identity, self.ledger.records[-1])

    def usage_fields(self, usage, model):
        return {
            "cache_hit_tokens": getattr(usage, "prompt_cache_hit_tokens", None),
            "cache_miss_tokens": getattr(usage, "prompt_cache_miss_tokens", None),
            "reasoning_tokens": getattr(
                getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None
            ),
            "cached_input_rate": self.settings.llm_reasoning_cached_input_usd_per_million
            if model == self.settings.llm_reasoning_model
            else self.settings.llm_cached_input_usd_per_million,
        }

    def rates(self, model):
        s = self.settings
        if model == s.llm_reasoning_model:
            return s.llm_reasoning_input_usd_per_million, s.llm_reasoning_output_usd_per_million
        return s.llm_input_usd_per_million, s.llm_output_usd_per_million

    def request(
        self, messages, *, tools=None, thinking=None, model=None, max_output=None, json_mode=False
    ):
        s = self.settings
        enabled = s.llm_thinking if thinking is None else thinking
        request = {
            "model": model or s.llm_model,
            "messages": messages,
            "max_tokens": max_output or s.llm_max_output_tokens,
            "extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}},
        }
        if limit := getattr(self.ledger, "output_limit", None):
            request["max_tokens"] = min(request["max_tokens"], limit)
        if scope := getattr(self.ledger, "user_scope", None):
            request["extra_body"]["user_id"] = scope
        if enabled:
            request["reasoning_effort"] = s.llm_reasoning_effort
        else:
            request["temperature"] = 0
        if tools:
            request["tools"] = tools
        if json_mode:
            request["response_format"] = {"type": "json_object"}
        return request

    @limited
    async def complete(self, messages, **kwargs):
        request = self.request(messages, **kwargs)
        rates = self.rates(request["model"])
        self.ledger.preflight(request, request["max_tokens"], *rates)
        reservation = await self.reserve(request, rates)
        started = time.monotonic()
        try:
            response = await self.client.chat.completions.create(**request)
        except BaseException as exc:
            self.ledger.record(
                model=request["model"],
                input_tokens=0,
                output_tokens=0,
                elapsed_ms=(time.monotonic() - started) * 1000,
                status=type(exc).__name__,
                input_rate=rates[0],
                output_rate=rates[1],
                usage_available=False,
            )
            await self.settle(reservation)
            raise
        usage = response.usage
        self.ledger.record(
            model=response.model,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
            elapsed_ms=(time.monotonic() - started) * 1000,
            input_rate=rates[0],
            output_rate=rates[1],
            usage_available=usage is not None,
            **self.usage_fields(usage, request["model"]),
        )
        await self.settle(reservation)
        if usage is None:
            raise RuntimeError("USAGE_UNAVAILABLE: stop rather than spend unmetered")
        choice = response.choices[0]
        return Completion(
            assistant_history(choice.message),
            usage.prompt_tokens,
            usage.completion_tokens,
            choice.finish_reason,
        )

    @limited
    async def stream(self, messages):
        request = self.request(messages)
        rates = self.rates(request["model"])
        self.ledger.preflight(request, request["max_tokens"], *rates)
        reservation = await self.reserve(request, rates)
        started = time.monotonic()
        usage = None
        content = []
        stream = None
        status = "ok"
        try:
            stream = await self.client.chat.completions.create(
                **request,
                stream=True,
                stream_options={"include_usage": True},
            )
            async for chunk in stream:
                self.received_stream = True
                if chunk.usage:
                    usage = chunk.usage
                if chunk.choices and chunk.choices[0].delta.content:
                    content.append(chunk.choices[0].delta.content)
        except BaseException as exc:
            status = type(exc).__name__
            raise
        finally:
            if stream is not None:
                await stream.close()
            self.ledger.record(
                model=request["model"],
                input_tokens=usage.prompt_tokens if usage else 0,
                output_tokens=usage.completion_tokens if usage else 0,
                elapsed_ms=(time.monotonic() - started) * 1000,
                status=status,
                input_rate=rates[0],
                output_rate=rates[1],
                usage_available=usage is not None,
                **self.usage_fields(usage, request["model"]),
            )
            await self.settle(reservation)
        if usage is None:
            raise RuntimeError("USAGE_UNAVAILABLE")
        return "".join(content), len(content)

    async def close(self):
        if self.owns_http_client:
            await self.client.close()

    @limited
    async def stream_completion(self, messages, *, tools, on_delta):
        """Product-facing provider stream: emit public content, assemble function-call deltas."""
        request = self.request(
            messages, tools=tools, thinking=False, max_output=self.settings.agent_max_output_tokens
        )
        rates = self.rates(request["model"])
        self.ledger.preflight(request, request["max_tokens"], *rates)
        reservation = await self.reserve(request, rates)
        started, usage, stream = time.monotonic(), None, None
        content, calls, finish, status, first_token = [], {}, "stop", "ok", None
        try:
            stream = await self.client.chat.completions.create(
                **request,
                stream=True,
                stream_options={"include_usage": True},
            )
            async for chunk in stream:
                self.received_stream = True
                if chunk.usage:
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish = choice.finish_reason or finish
                if choice.delta.content:
                    first_token = first_token or time.monotonic()
                    content.append(choice.delta.content)
                    await on_delta(choice.delta.content)
                for part in choice.delta.tool_calls or []:
                    first_token = first_token or time.monotonic()
                    call = calls.setdefault(
                        part.index,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if part.id:
                        call["id"] = part.id
                    if part.function:
                        call["function"]["name"] += part.function.name or ""
                        call["function"]["arguments"] += part.function.arguments or ""
        except BaseException as exc:
            status = type(exc).__name__
            raise
        finally:
            if stream is not None:
                await stream.close()
            self.ledger.record(
                model=request["model"],
                input_tokens=usage.prompt_tokens if usage else 0,
                output_tokens=usage.completion_tokens if usage else 0,
                elapsed_ms=(time.monotonic() - started) * 1000,
                status=status,
                input_rate=rates[0],
                output_rate=rates[1],
                usage_available=usage is not None,
                ttft_ms=round((first_token - started) * 1000, 3) if first_token else None,
                **self.usage_fields(usage, request["model"]),
            )
            await self.settle(reservation)
        if usage is None:
            raise RuntimeError("USAGE_UNAVAILABLE")
        message = {"role": "assistant", "content": "".join(content)}
        if calls:
            message["tool_calls"] = [calls[i] for i in sorted(calls)]
        return Completion(message, usage.prompt_tokens, usage.completion_tokens, finish)
