"""Cross-process write-ahead request/cost reservation for explicitly authorized experiments."""

import asyncio
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from uuid import uuid4

from backend.app.core.settings import ROOT
from experiments.native_loop.budget import BudgetExceeded


class SpendGuard:
    def __init__(self, authorization, path=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", authorization):
            raise ValueError("INVALID_AUTHORIZATION_ID")
        source = ROOT / f"evals/authorizations/{authorization}.json"
        self.limits = json.loads(source.read_text(encoding="utf-8"))
        self.fingerprint = hashlib.sha256(source.read_text(encoding="utf-8").encode()).hexdigest()
        self.path = path or ROOT / f".runtime/budgets/{authorization}.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("create table if not exists authorization(fingerprint text primary key)")
            existing = db.execute("select fingerprint from authorization").fetchone()
            if existing and existing[0] != self.fingerprint:
                raise ValueError("AUTHORIZATION_CHANGED_AFTER_SPENDING")
            db.execute("insert or ignore into authorization values(?)", (self.fingerprint,))
            db.execute("""create table if not exists attempts(
                id text primary key, model text not null, state text not null,
                reserved_usd text not null, charged_usd text not null,
                input_tokens integer, output_tokens integer, cache_hit_tokens integer,
                cache_miss_tokens integer, reasoning_tokens integer,
                status text, created_at text default current_timestamp)""")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute("pragma busy_timeout=5000")
            with db:
                yield db
        finally:
            db.close()

    def _reserve(self, model, cost):
        with self.connect() as db:
            db.execute("begin immediate")
            rows = db.execute("select charged_usd from attempts").fetchall()
            if len(rows) >= self.limits["max_requests"]:
                raise BudgetExceeded("authorization_request_cap")
            if sum((Decimal(v[0]) for v in rows), Decimal(0)) + cost > Decimal(
                self.limits["max_cost_usd"]
            ):
                raise BudgetExceeded("authorization_cost_cap")
            identity = uuid4().hex
            db.execute(
                "insert into attempts(id,model,state,reserved_usd,charged_usd) values(?,?,?,?,?)",
                (identity, model, "inflight", str(cost), str(cost)),
            )
            return identity

    async def reserve(self, model, cost):
        return await asyncio.to_thread(self._reserve, model, cost)

    def _settle(self, identity, record):
        with self.connect() as db:
            db.execute("begin immediate")
            if record.get("usage_available"):
                db.execute(
                    """update attempts set state='metered',charged_usd=?,input_tokens=?,
                    output_tokens=?,cache_hit_tokens=?,cache_miss_tokens=?,reasoning_tokens=?,status=?
                    where id=? and state='inflight'""",
                    (
                        record["estimated_cost_usd"],
                        record["input_tokens"],
                        record["output_tokens"],
                        record.get("cache_hit_tokens"),
                        record.get("cache_miss_tokens"),
                        record.get("reasoning_tokens"),
                        record["status"],
                        identity,
                    ),
                )
            else:
                db.execute(
                    "update attempts set state='unknown_reserved',status=? "
                    "where id=? and state='inflight'",
                    (record["status"], identity),
                )

    async def settle(self, identity, record):
        await asyncio.to_thread(self._settle, identity, record)

    def snapshot(self):
        with self.connect() as db:
            rows = db.execute(
                "select state,charged_usd,input_tokens,output_tokens,"
                "cache_hit_tokens,cache_miss_tokens "
                "from attempts"
            ).fetchall()
        charge = sum((Decimal(v[1]) for v in rows), Decimal(0))
        return {
            "authorization_id": self.limits["id"],
            "max_requests": self.limits["max_requests"],
            "max_cost_usd": self.limits["max_cost_usd"],
            "requests_reserved": len(rows),
            "requests_remaining": self.limits["max_requests"] - len(rows),
            "charged_or_reserved_upper_usd": str(charge),
            "usd_remaining": str(max(Decimal(0), Decimal(self.limits["max_cost_usd"]) - charge)),
            "metered_requests": sum(v[0] == "metered" for v in rows),
            "unknown_or_inflight": sum(v[0] != "metered" for v in rows),
            "known_input_tokens": sum(v[2] or 0 for v in rows),
            "known_output_tokens": sum(v[3] or 0 for v in rows),
            "known_cache_hit_tokens": sum(v[4] or 0 for v in rows),
            "known_cache_miss_tokens": sum(v[5] or 0 for v in rows),
            "cost_basis": "configured peak estimate; unknown/inflight reserved, not invoice",
        }
