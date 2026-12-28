import json
from dataclasses import dataclass, field
from decimal import Decimal


class BudgetExceeded(RuntimeError):
    pass


def upper_token_estimate(value) -> int:
    """Conservative UTF-8 byte bound, NOT a tokenizer or provider usage count."""
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) + 256


@dataclass
class UsageLedger:
    max_calls: int
    max_tokens: int
    max_cost_usd: Decimal
    input_rate: Decimal
    output_rate: Decimal
    records: list[dict] = field(default_factory=list)

    @property
    def tokens(self):
        return sum(r["input_tokens"] + r["output_tokens"] for r in self.records)

    @property
    def cost(self):
        return sum(
            (
                Decimal(r["estimated_cost_usd"]) + Decimal(r.get("reserved_upper_cost_usd", "0"))
                for r in self.records
            ),
            Decimal(0),
        )

    def preflight(self, request, max_output, input_rate=None, output_rate=None):
        if any(not r["usage_available"] and not r.get("retry_safe") for r in self.records):
            raise BudgetExceeded("usage_unavailable")
        if len(self.records) >= self.max_calls:
            raise BudgetExceeded("batch_call_budget")
        predicted_input = upper_token_estimate(request)
        reserved = sum(r.get("reserved_upper_tokens", 0) for r in self.records)
        if self.tokens + reserved + predicted_input + max_output > self.max_tokens:
            raise BudgetExceeded("batch_token_budget")
        rate_in = self.input_rate if input_rate is None else input_rate
        rate_out = self.output_rate if output_rate is None else output_rate
        projected = (predicted_input * rate_in + max_output * rate_out) / 1_000_000
        if self.cost + projected > self.max_cost_usd:
            raise BudgetExceeded("batch_cost_budget")

    def record(
        self,
        *,
        model,
        input_tokens,
        output_tokens,
        elapsed_ms,
        status="ok",
        input_rate=None,
        output_rate=None,
        usage_available=True,
        cache_hit_tokens=None,
        cache_miss_tokens=None,
        reasoning_tokens=None,
        cached_input_rate=None,
        ttft_ms=None,
    ):
        rate_in = self.input_rate if input_rate is None else input_rate
        rate_out = self.output_rate if output_rate is None else output_rate
        cost = (input_tokens * rate_in + output_tokens * rate_out) / 1_000_000
        valid_cache = (
            cache_hit_tokens is not None
            and cache_miss_tokens is not None
            and cache_hit_tokens >= 0
            and cache_miss_tokens >= 0
            and cache_hit_tokens + cache_miss_tokens == input_tokens
        )
        if valid_cache and cached_input_rate is not None:
            cost = (
                cache_hit_tokens * cached_input_rate
                + cache_miss_tokens * rate_in
                + output_tokens * rate_out
            ) / 1_000_000
        self.records.append(
            {
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "elapsed_ms": round(elapsed_ms, 2),
                "status": status,
                "usage_available": usage_available,
                "estimated_cost_usd": str(cost),
                "cache_hit_tokens": cache_hit_tokens if valid_cache else None,
                "cache_miss_tokens": cache_miss_tokens if valid_cache else None,
                "reasoning_tokens": reasoning_tokens,
                "ttft_ms": ttft_ms,
            }
        )

    def summary(self):
        cache_complete = bool(self.records) and all(
            r.get("cache_hit_tokens") is not None for r in self.records
        )
        return {
            "calls": len(self.records),
            "total_tokens": self.tokens,
            "estimated_cost_usd": str(self.cost),
            "currency": "USD",
            "cost_basis": "configured peak cache-miss rates; estimate, not invoice",
            "unknown_upper_reserved_cost_usd": str(
                sum(
                    (Decimal(r.get("reserved_upper_cost_usd", "0")) for r in self.records),
                    Decimal(0),
                )
            ),
            "usage_complete": all(r["usage_available"] for r in self.records),
            "input_tokens": sum(r["input_tokens"] for r in self.records),
            "output_tokens": sum(r["output_tokens"] for r in self.records),
            "cache_hit_tokens": sum(r["cache_hit_tokens"] for r in self.records)
            if cache_complete
            else None,
            "cache_miss_tokens": sum(r["cache_miss_tokens"] for r in self.records)
            if cache_complete
            else None,
            "provider_cache_hit_rate": (
                sum(r["cache_hit_tokens"] for r in self.records)
                / sum(r["input_tokens"] for r in self.records)
            )
            if cache_complete and sum(r["input_tokens"] for r in self.records)
            else None,
        }
