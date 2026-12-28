"""Bounded per-attempt counters. No prompts, SQL text, parameters or private reasoning."""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps

current = ContextVar("chargepilot_performance", default=None)


class Performance:
    def __init__(self):
        self.started = time.perf_counter()
        self.started_epoch = time.time()
        self.data = {"version": "harness-perf-v1", "spans": {}, "counters": {}}

    def restore(self, previous, version, submitted):
        self.data = deepcopy(previous or self.data)
        self.data.setdefault("spans", {})
        self.data.setdefault("version", "harness-perf-v1")
        self.data.setdefault("counters", {})
        self.data.setdefault("submitted_at_epoch", submitted)
        self.data.setdefault("queue_ms", max(0, (self.started_epoch - submitted) * 1000))
        self.version = version

    def elapsed_from_submit(self):
        return max(0, (time.time() - self.data["submitted_at_epoch"]) * 1000)

    def mark(self, name):
        self.data.setdefault(name, round(self.elapsed_from_submit(), 3))

    def add(self, name, elapsed_ms):
        row = self.data["spans"].setdefault(name, {"count": 0, "total_ms": 0, "max_ms": 0})
        row["count"] += 1
        row["total_ms"] = round(row["total_ms"] + elapsed_ms, 3)
        row["max_ms"] = round(max(row["max_ms"], elapsed_ms), 3)

    def count(self, name, value=1):
        counters = self.data["counters"]
        counters[name] = counters.get(name, 0) + value

    def snapshot(self):
        data = deepcopy(self.data)
        attempts = [v for v in data.get("attempts", []) if v["lease_version"] != self.version]
        data["attempts"] = [
            *attempts[-31:],
            {
                "lease_version": self.version,
                "active_ms": round((time.perf_counter() - self.started) * 1000, 3),
            },
        ]
        data["measurement_basis"] = (
            "server durable event availability, not network/DOM paint; "
            "spans overlap; SQL cursor duration excludes pool acquisition/commit"
        )
        return data


@contextmanager
def span(name):
    perf = current.get()
    started = time.perf_counter()
    try:
        yield
    finally:
        if perf:
            perf.add(name, (time.perf_counter() - started) * 1000)


def measured(name):
    def decorate(fn):
        @wraps(fn)
        async def run(*args, **kwargs):
            with span(name):
                return await fn(*args, **kwargs)

        return run

    return decorate


def count(name, value=1):
    if perf := current.get():
        perf.count(name, value)


def usage(ledger):
    result = {**ledger.summary(), "requests": ledger.records}
    if origin := getattr(ledger, "answer_origin", None):
        result["answer_origin"] = origin
    if perf := current.get():
        result["performance"] = perf.snapshot()
    return result
