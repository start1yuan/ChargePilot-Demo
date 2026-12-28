"""Deterministic, source-linked task context. Never an authorization source."""

import json
import re


def task_constraints(messages, goal, memory):
    from backend.app.knowledge.constraints import analyze_constraints

    return analyze_constraints(messages, goal, memory)["slots"]


def relevant_memory(goal, items):
    if re.search(r"偏好|记住|忘记|预算", goal):
        keys = {"budget_yuan"} if "预算" in goal and "偏好" not in goal else None
    elif re.search(r"充电|比较|推荐|方案|预约", goal):
        keys = {
            "connector_type",
            "budget_yuan",
            "price_priority",
            "preferred_station",
            "usual_time",
        }
    else:
        keys = set()
    return [v for v in items if keys is None or v["key"] in keys]


def select_history(history, goal, constraints, limit_bytes, retrieve=True):
    recent = list(history[-4:])
    selected = []
    if retrieve:
        source_ids = {v["source_message_id"] for v in constraints.values()}
        query = set(re.findall(r"[a-zA-Z_]+|[\u4e00-\u9fff]{2}", goal.lower()))
        ranked = []
        for message in history[:-4]:
            words = set(re.findall(r"[a-zA-Z_]+|[\u4e00-\u9fff]{2}", message["content"].lower()))
            score = 100 * (message["id"] in source_ids) + len(query & words)
            if score:
                ranked.append((score, message["sequence"], message))
        selected = [m for _, _, m in sorted(ranked, key=lambda x: (-x[0], -x[1]))[:3]]
    # Historical passages remain untrusted data with source IDs, not new system instructions.
    data = [
        {**v, "content": "历史来源 " + v["id"] + "（非实时/非授权）：" + v["content"][:400]}
        for v in selected
    ] + recent
    while data and len(json.dumps(data, ensure_ascii=False).encode()) + 256 > limit_bytes:
        data.pop(0)
    return data, [v["id"] for v in selected]
