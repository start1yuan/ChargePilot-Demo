"""Finite-domain, polarity-aware task parser. No model calls and no memory writes."""

import re
import time

RULE_VERSION = "constraints-v3-harness-20261202"
TYPE = {"慢充": "ac", "快充": "dc", "交流充电": "ac", "直流充电": "dc"}
NEGATIVE = r"不要|不用|不选|排除|不考虑|不接受|不能|不是|不支持|不允许"
CORRECT = r"改为|改成|换成|纠正|最终|改主意|而是|实际要求"


def analyze_constraints(messages, goal, memory, *, structured=False):
    slots, events, issues, excluded = {}, [], [], set()
    active = {
        v["key"]: v
        for v in memory
        if v.get("status", "active") == "active"
        and (v.get("expires_at") is None or v["expires_at"] > time.time())
    }
    invalid = set()
    excluded_piles = set()
    comparison = {}
    for message in [*messages, {"id": "current_goal", "role": "user", "content": goal}]:
        if message["role"] != "user":
            continue
        current = message["id"] == "current_goal"
        raw = message["content"]
        if (
            message.get("valid") is False
            or message.get("status") in {"deleted", "expired"}
            or (message.get("expires_at") is not None and message["expires_at"] <= time.time())
            or re.search(r"已过期|已作废|不再适用", raw)
        ):
            continue
        text = re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"|‘[^’]*’', "引用已省略", raw)
        positives, negatives, numbers = set(), set(), {}
        message_excluded_piles = set()
        carry, hypothetical = None, False
        for clause in re.split(r"[，,。；;！!\n]|但是|但|随后|然后", text):
            if re.search(r"本次|现在|实际要求|最终", clause):
                hypothetical = False
            if re.search(r"如果|假如|假设|例如|举例|^若", clause):
                hypothetical = True
            background = re.search(
                r"(?:别人|他人|朋友|有人|文档|工具).{0,5}(?:说|要求|提到)"
                r"|(?:前面|以前|原来|之前).{0,5}(?:说|喜欢|选择|用)"
                r"|^(?:工具结果|历史摘要|历史记录|引用)[:：]",
                clause,
            )
            if structured and re.search(r"^(?:资料|档案|别人|他人).{0,12}(?:默认|原先)", clause):
                background = not re.search(r"本次|现在|以此为准", clause)
            if hypothetical or background or "引用已省略" in clause:
                events.append(
                    {"source_message_id": message["id"], "rule": "non_asserted_background"}
                )
                continue
            if re.search(r"是否|是不是|哪种|什么|吗[？?]?$", clause) and not re.search(
                r"只要|只考虑|改成|改为", clause
            ):
                continue
            hits = list(re.finditer("|".join(TYPE), clause))
            if structured and re.search(r"快慢充.*(?:都|均).*不|快慢充不都", clause):
                if not re.search(r"只要|只考虑|改成|改为|不选|不用", clause):
                    continue
            for index, hit in enumerate(hits):
                value = TYPE[hit[0]]
                # Negation scopes to the next mention, rather than bleeding across types.
                start = hits[index - 1].end() if index else 0
                prefix, suffix = clause[start : hit.start()], clause[hit.end() :]
                negative = bool(
                    re.search(NEGATIVE, prefix[-9:])
                    or (
                        index == len(hits) - 1
                        and re.search(r"^(?:都|均)?(?:不要|排除|不接受)", suffix)
                    )
                )
                if (
                    index
                    and TYPE[hits[index - 1][0]] in negatives
                    and re.fullmatch(r"\s*(?:和|及|与|、|或)\s*", prefix)
                ):
                    negative = True
                if re.search(r"(?:都|均)(?:不要|排除|不接受)", clause):
                    negative = True
                if negative:
                    negatives.add(value)
                else:
                    if re.search(CORRECT, prefix) or (
                        "不是" in clause and re.search(r"(?:是|而是)\s*$", prefix)
                    ):
                        positives.clear()
                        negatives.discard(value)
                    positives.add(value)
            if "预算" in clause:
                carry = "budget_yuan"
            elif re.search(r"电量|kwh|度电|千瓦时", clause, re.I):
                carry = "energy_kwh"
            if carry:
                pattern = (
                    r"\d+(?:\.\d+)?(?=\s*元)"
                    if carry == "budget_yuan"
                    else r"\d+(?:\.\d+)?(?=\s*(?:kwh|度电|千瓦时))"
                )
                number_hits = list(re.finditer(pattern, clause, re.I))
                if not number_hits and re.match(r"\s*(?:是|改为|改成|而是)", clause):
                    number_hits = list(re.finditer(r"\d+(?:\.\d+)?", clause))[:1]
                for hit in number_hits:
                    prefix = clause[: hit.start()]
                    upper = bool(re.search(r"不超过|不高于|不要超过|上限", prefix))
                    if re.search(r"不低于|至少", prefix):
                        issues.append("unsupported_lower_bound:" + carry)
                        invalid.add(carry)
                    elif (
                        re.search(NEGATIVE, prefix[-10:])
                        and not upper
                        and not (structured and re.search(r"(?:而是|改成|改为)\s*$", prefix))
                    ):
                        invalid.add(carry)
                    else:
                        if (
                            carry in numbers
                            and numbers[carry] != hit[0]
                            and not re.search(CORRECT + r"|^\s*是", prefix)
                        ):
                            issues.append("ambiguous_numeric:" + carry)
                            invalid.add(carry)
                        else:
                            numbers[carry] = hit[0]
                            invalid.discard(carry)
            piles = list(re.finditer(r"sim-station-\d{2}:(?:ac|dc)", clause))
            for index, pile in enumerate(piles):
                prefix = clause[piles[index - 1].end() if index else 0 : pile.start()]
                if re.search(NEGATIVE, prefix[-9:]):
                    message_excluded_piles.add(pile[0])
                    continue
                correction = re.search(CORRECT + r"|^\s*是", prefix)
                if "pile_id" in numbers and numbers["pile_id"] != pile[0] and not correction:
                    invalid.add("pile_id")
                    issues.append("ambiguous_resource:pile_id")
                else:
                    numbers["pile_id"] = pile[0]
                    if correction:
                        invalid.discard("pile_id")
                        issues = [i for i in issues if i != "ambiguous_resource:pile_id"]
                        message_excluded_piles.discard(pile[0])
        chosen = None
        if positives & negatives or len(negatives) == 2:
            issues.append("connector_unsatisfiable")
            invalid.add("connector_type")
        elif len(positives) > 1:
            if re.search(r"都可以|均可|不限", text):
                chosen = "all"
            else:
                issues.append("connector_ambiguous")
                invalid.add("connector_type")
        elif positives:
            chosen = next(iter(positives))
        elif negatives:
            chosen = next(iter({"ac", "dc"} - negatives))
        if chosen:
            invalid.discard("connector_type")
            issues = [i for i in issues if not i.startswith("connector_")]
            numbers["connector_type"] = chosen
        for key, value in numbers.items():
            if current or key not in active:
                slots[key] = {
                    "value": value,
                    "source_message_id": message["id"],
                    "scope": "temporary_task",
                    "rule": RULE_VERSION,
                    "validity": "current" if current else "valid_history",
                }
        if current:
            excluded = negatives
            excluded_piles = message_excluded_piles
    for key in invalid:
        slots.pop(key, None)
    effective = {
        k: {
            "value": v["value"],
            "scope": "long_term_default",
            "version": v.get("version"),
            "source_message_id": v.get("source_message_id"),
            "memory_id": v.get("id"),
        }
        for k, v in active.items()
        if k not in invalid and v.get("value") is not None
    }
    effective.update(slots)
    status = (
        "unsatisfiable"
        if "connector_unsatisfiable" in issues
        else "needs_clarification"
        if invalid or issues
        else "resolved"
        if effective
        else "none"
    )
    if (
        status in {"none", "resolved"}
        and not slots
        and re.search(r"推荐|比较|预约", goal)
        and re.search(r"如果|假设|别人|引用", goal)
    ):
        status = "needs_clarification"
    reservation_mentions = list(re.finditer("预约", goal))
    affirmative_reservation = any(
        not re.search(
            r"(?:不|不要|无需|别|不能).{0,4}$|(?:取消|查询|查看|已有|已完成)\s*$",
            goal[max(0, hit.start() - 10) : hit.start()],
        )
        for hit in reservation_mentions
    )
    if structured:
        reference_read = re.search(r"查(?:看|询)?|读取|核对|检查|复述|确认", goal)
        reference_id = re.search(r"\b[0-9a-f]{32}\b|sim-anomaly-reservation", goal)
        explicit_write = re.search(
            r"下单|创建预约|发起预约|(?:请|帮我|为我|替我)预约|提交预约", goal
        )
        if reference_read and reference_id and not explicit_write:
            affirmative_reservation = False
        separated = re.search(r"分别|各用一次|各查|各筛|两份", goal)
        piles = list(dict.fromkeys(re.findall(r"sim-station-\d{2}:(?:ac|dc)", goal)))
        if separated and not affirmative_reservation:
            if len(piles) > 1 and issues == ["ambiguous_resource:pile_id"]:
                comparison["pile_ids"] = piles
            if (
                "connector_ambiguous" in issues
                and re.search(r"公开", goal)
                and re.search(r"模拟", goal)
            ):
                comparison["search_sources"] = ["public", "simulated"]
    reservation_intent = affirmative_reservation and not re.search(
        r"规则|原理|如何|怎么|怎样|吗|是否|能否|[？?]", goal
    )
    if reservation_intent and (
        "energy_kwh" not in effective
        or not re.search(r"\d{4}-\d{2}-\d{2}|明天|今天|\d{1,2}点", goal)
    ):
        status = "needs_clarification"
        issues.append("reservation_parameters_missing")
    result = {
        "slots": slots,
        "effective": effective,
        "excluded_types": sorted(excluded),
        "excluded_pile_ids": sorted(excluded_piles),
        "status": status,
        "issues": sorted(set(issues)),
        "events": events[-8:],
        "rule_version": RULE_VERSION,
    }
    if comparison:
        result["read_comparison"] = comparison
    return result
