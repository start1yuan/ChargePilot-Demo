"""User deliverables and verified business values for guarded final assembly."""

import re
from decimal import Decimal, InvalidOperation

from backend.app.agent.paths import render_read

FIELDS = {
    "connector_type": ("charging_type", "充电类型", r"充电类型|快慢充|快充|慢充"),
    "budget_yuan": ("budget", "预算", r"预算|费用上限"),
    "energy_kwh": ("energy_kwh", "电网电量", r"电量|kwh|度电"),
}
CONNECTORS = {"ac": "交流慢充（AC）", "dc": "直流快充（DC）", "all": "不限"}
REQUEST_RECAP = re.compile(r"复述|重述|回顾|概括|核对.*约束|列出.*约束|说明.*(?:预算|电量)")


def response_contract(goal, policy):
    # Facts retain source, validity and scope throughout context compaction.
    effective = policy.get("effective", {})
    requested = [
        key
        for key, (_, _, pattern) in FIELDS.items()
        if REQUEST_RECAP.search(goal) and re.search(pattern, goal, re.I)
    ]
    return {
        "version": 1,
        "required_fields": requested,
        "hard_constraints": {
            key: item for key, item in effective.items() if item.get("scope") == "temporary_task"
        },
        "verified_fields": {},
        "missing_fields": requested.copy(),
        "tool_evidence": [],
        "citations": [],
        "safety": {"constraint_status": policy.get("status", "none")},
    }


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def format_value(key, value):
    if key == "connector_type":
        return CONNECTORS.get(value)
    number = decimal_value(value)
    return f"{number:f} {'元' if key == 'budget_yuan' else 'kWh'}" if number is not None else None


def recommendation_fields(contract, call):
    """Use the successful call to corroborate a value absent from retained context."""
    args = call.args or {}
    verified, mismatches = {}, []
    for name, (argument, _, _) in FIELDS.items():
        applied = args.get(argument)
        hard = contract["hard_constraints"].get(name, {}).get("value")
        left, right = (
            (hard, applied)
            if name == "connector_type"
            else (decimal_value(hard), decimal_value(applied))
        )
        if hard is not None and left != right:
            mismatches.append(name)
        elif format_value(name, applied) is not None:
            verified[name] = {"value": applied, "source": "successful_recommendation_parameters"}
    contract["verified_fields"] = verified
    contract["safety"]["mismatched_constraints"] = mismatches
    contract["tool_evidence"].append({"name": call.name, "id": call.id})
    contract["missing_fields"] = [
        name for name in contract["required_fields"] if name not in verified
    ]
    return mismatches


def field_summary(contract):
    parts = []
    for name in contract["required_fields"]:
        label = FIELDS[name][1]
        value = contract["verified_fields"].get(name)
        rendered = format_value(name, value["value"]) if value else "无法从已核验结果确认"
        parts.append(f"{label} {rendered}")
    return "本次有效约束：" + "，".join(parts) + "。" if parts else ""


def verify_recapped_constraints(contract):
    contract["verified_fields"] = {
        name: {"value": fact["value"], "source": fact["source_message_id"]}
        for name, fact in contract["hard_constraints"].items()
        if name in FIELDS and format_value(name, fact["value"]) is not None
    }
    contract["missing_fields"] = [
        name for name in contract["required_fields"] if name not in contract["verified_fields"]
    ]


def requested_read_sections(goal, calls, contract):
    signs = {
        "get_credit_balance": r"可用额度|信用额度|信用余额|信用账户|信用还剩",
        "get_bill_details": r"账单|账目|分项",
    }
    sections = []
    for name, pattern in signs.items():
        selected = next((v for v in reversed(calls) if v.name == name), None)
        if selected and re.search(pattern, goal):
            contract["tool_evidence"].append({"id": selected.id, "name": name})
            data = selected.result["data"]
            if (
                name == "get_credit_balance"
                or {"energy_fee", "service_fee", "total_fee"} <= data.get("order", {}).keys()
            ):
                sections.append(render_read(name, selected.result))
    return sections


def comparison_sections(policy, calls, contract):
    comparison = policy.get("read_comparison", {})
    sections = []
    for call in calls:
        data = call.result["data"]
        if call.name == "calculate_charging_cost" and call.args["pile_id"] in comparison.get(
            "pile_ids", []
        ):
            part = f"{call.args['pile_id']} 的预计总费为 {data['total_fee']} 元。"
        elif call.name == "search_stations" and call.args["source"] in comparison.get(
            "search_sources", []
        ):
            part = render_read(call.name, call.result)
        else:
            continue
        contract["tool_evidence"].append({"id": call.id, "name": call.name})
        sections.append(part)
    return sections
