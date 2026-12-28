"""Deterministic context budgeting; protected business state is never silently truncated."""

import hashlib
import json
import re
from copy import deepcopy

from experiments.native_loop.budget import BudgetExceeded, upper_token_estimate


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def task_level(goal):
    if (
        re.search(r"继续|之前|早先|然后|同时|并且|既要|审批|多步", goal)
        or len(goal.encode()) > 1000
    ):
        return "complex"
    if len(goal) < 80 and re.search(
        r"^(?:请)?(?:查询|查看|列出|解释|说明|介绍)|我.*(?:偏好|预算).*多少", goal
    ):
        return "simple"
    return "standard"


def context_plan(goal, settings):
    level = task_level(goal)
    return {
        "planner": "adaptive-v1",
        "level": level,
        "input_budget_upper_bound": min(
            settings.harness_input_budgets[level], settings.token_budget
        ),
        "output_budget": min(
            settings.harness_output_budgets[level], settings.agent_max_output_tokens
        ),
        "conversation_bytes": {"simple": 1200, "standard": 3000, "complex": 6000}[level],
        "memory_bytes": {"simple": 800, "standard": 1600, "complex": 2400}[level],
        "evidence_bytes": {"simple": 1800, "standard": 3600, "complex": 5000}[level],
        "tool_result_bytes": settings.harness_tool_result_bytes,
        "protected": [
            "original_goal",
            "safety",
            "task_constraints",
            "pending_approvals",
            "operation_ids",
            "committed_receipts",
            "versions",
        ],
        "estimate_method": (
            "UTF8 byte upper bounds, not exact token allocation; provider usage recorded separately"
        ),
    }


def deduplicate_history(history):
    seen, result = set(), []
    for message in reversed(history):
        key = (message["role"], message["content"])
        if key not in seen:
            result.append(message)
            seen.add(key)
    return list(reversed(result)), len(history) - len(result)


def split_stable_prefix(system):
    fixed, dynamic = [], []
    for line in system.splitlines():
        if re.match(r"[A-Z_]+_JSON=", line):
            key, value = line.split("=", 1)
            dynamic.append(key + "=" + canonical(json.loads(value)))
        elif line.startswith("服务端北京时间："):
            dynamic.append(line)
        else:
            fixed.append(line)
    return "\n".join(fixed), "\n".join(dynamic)


def request_manifest(messages, tools, plan):
    size = upper_token_estimate({"messages": messages, "tools": tools})
    original = next((v["content"] for v in reversed(messages) if v["role"] == "user"), "")
    critical = len(original.encode())
    manifest = {
        **plan,
        "actual_request_bytes_upper_bound": size,
        "budget_usage_ratio": size / plan["input_budget_upper_bound"],
        "tool_schema_bytes": len(canonical(tools).encode()),
        "leading_system_sha256": hashlib.sha256(messages[0]["content"].encode()).hexdigest(),
        "current_input_bytes": critical,
    }
    # No schema/safety/goal slicing: failing admission is safer than losing a condition.
    if size > plan["input_budget_upper_bound"]:
        raise BudgetExceeded("adaptive_context_protected_budget")
    return manifest


def project_tool_result(name, result, limit):
    value = deepcopy(result)
    data = value.get("data", {})
    if name == "search_stations" and isinstance(data.get("items"), list):
        keep = {
            "id",
            "display_name",
            "source",
            "simulated",
            "coordinate_status",
            "geocoding",
            "construction_site",
            "station_total_power_kw",
            "piles_num",
            "charging_gun_num",
            "dc_charging_gun_num",
            "ac_charging_gun_num",
        }
        data["items"] = [{k: v for k, v in item.items() if k in keep} for item in data["items"][:3]]
    elif name == "search_knowledge" and isinstance(data.get("items"), list):
        keep = {"id", "title", "section", "version", "content", "citation", "scope", "content_hash"}
        data["items"] = [{k: v for k, v in item.items() if k in keep} for item in data["items"]]
    # Prices, payment/approval/receipt/unknown-tool payloads retain their full meaning.
    if len(canonical(value).encode()) > limit:
        return result, {
            "mode": "unmodified_protected_oversize",
            "bytes": len(canonical(result).encode()),
        }
    return value, {
        "mode": "field_projection" if value != result else "canonical_json",
        "before_bytes": len(json.dumps(result, ensure_ascii=False).encode()),
        "after_bytes": len(canonical(value).encode()),
    }
