"""Conservative single-task fast paths; all calls still pass the normal Executor."""

import json
import re
from decimal import Decimal


def context_value(messages, key):
    for message in messages:
        if message["role"] == "system":
            for line in message.get("content", "").splitlines():
                if line.startswith(key + "="):
                    return json.loads(line.split("=", 1)[1])
    return {}


def fast_read(goal):
    text = goal.strip().rstrip("。？！!? ")
    if re.fullmatch(
        r"(?:请)?(?:查询|查看|查一下)(?:我(?:的)?|当前)?(?:模拟)?(?:信用|可用)(?:额度|余额)", text
    ):
        return "get_credit_balance", {}
    station = re.fullmatch(r"(?:请)?(?:查询|查看|列出)(?:全部|当前)?(公开|模拟)(?:充电)?站点", text)
    if station:
        return "search_stations", {"source": "public" if station[1] == "公开" else "simulated"}
    bill = re.fullmatch(
        r"(?:请)?(?:查询|查看|读取|分析|检查)(?:我的|本人)(?:模拟)?账单"
        r"(?:编号|ID)?[:： ]?([A-Za-z0-9_-]{1,64})",
        text,
    )
    if bill:
        return "get_bill_details", {"bill_id": bill[1]}
    if re.fullmatch(
        r"我(?:(?:保存|记住|设置)(?:过)?)?的?(?:充电)?(?:预算|偏好|充电类型|常用站|常用时间)(?:是(?:多少|什么)|有(?:哪些|什么)|多少)?",
        text,
    ):
        return "get_charging_preferences", {}
    return None


def public_plan(goal):
    if re.search(r"账单|信用|额度|支付|还款|退款", goal):
        intent = "billing"
    elif re.search(r"故障|工单|售后|异常", goal):
        intent = "support"
    elif re.search(r"充电|站点|预约|快充|慢充|预算|偏好|推荐|取消", goal):
        intent = "charging"
    else:
        return None
    return {
        "intent": intent,
        "steps": ["核对目标、有效约束与来源", "通过受控工具取得结果，写操作逐项审批"],
    }


def evidence_fast(goal, assessment):
    return bool(
        assessment
        and re.search(r"^(?:请)?(?:解释|说明|介绍|讲讲)|规则|原理|手册", goal)
        and not re.search(r"(?:帮我|替我|为我|我要).*(?:预约|支付|取消|创建)", goal)
        and not re.search(
            r"然后|之后|同时|并且|(?:并|再|以及|且).{0,6}(?:预约|支付|创建|取消|退款)"
            r"|[，,；;]\s*(?:请)?(?:预约|支付|取消|创建|提交|申请退款)",
            goal,
        )
    )


def after_tool_can_finish(goal, name):
    # Never stop a multi-action plan after its first successful tool.
    if re.search(r"然后|再|同时|先|之后|并且|另外|顺便", goal):
        return False
    if name == "recommend_stations":
        return bool(
            re.search(r"推荐|比较|方案", goal)
            and not re.search(r"(?<!不)预约|支付|创建|工单|退款", goal)
        )
    patterns = {
        "reserve_charger": r"^(?:请)?(?:帮我)?预约",
        "cancel_reservation": r"^(?:请)?(?:帮我)?取消(?:我的|模拟)?预约",
        "create_simulated_payment": r"^(?:请)?(?:帮我)?(?:支付|还款)",
        "create_support_ticket": r"^(?:请)?(?:帮我)?(?:创建|提交).*(?:工单|售后)",
    }
    return bool(
        name in patterns
        and re.search(patterns[name], goal)
        and not re.search(r"解释|查询|比较|推荐|和|、", goal)
    )


def render_read(name, observation):
    if not observation.get("ok"):
        return (
            "后端未执行本次请求："
            + observation.get("code", "UNCONFIRMED")
            + "。未确认新的业务提交。"
        )
    data = observation["data"]
    if name == "get_credit_balance":
        return (
            f"当前模拟可用额度{data['available_amount']}元；上限{data['limit_amount']}元，"
            f"冻结{data['held_amount']}元，待还{data['outstanding_amount']}元。以本次数据库读取为准。"
        )
    if name == "search_stations":
        items = data.get("items", [])
        return (
            "本次数据库站点候选：\n"
            + "\n".join(
                f"{v['display_name']}（{v['id']}），"
                + ("独立模拟站点" if v["simulated"] else "匿名公开历史站点，实时状态未知")
                + "。"
                for v in items
            )
            + "\n未执行预约。"
        )
    if name == "get_bill_details":
        order = data["order"]
        parts = Decimal(order["energy_fee"]) + Decimal(order["service_fee"])
        delta = Decimal(order["total_fee"]) - parts
        return (
            f"模拟账单{order['id']}总额{order['total_fee']}元，电费{order['energy_fee']}元、"
            f"服务费{order['service_fee']}元；分项合计{parts:.2f}元，差额{delta:.2f}元。"
            f"状态{order['status']}；没有执行支付或退款。"
        )
    if name == "get_charging_preferences":
        labels = {
            "budget_yuan": "预算（元）",
            "connector_type": "充电类型",
            "usual_time": "常用时间",
            "preferred_station": "常用站",
            "price_priority": "排序偏好",
        }
        items = data.get("items", [])
        return (
            (
                "当前有效的本人已保存偏好："
                + "；".join(labels.get(v["key"], v["key"]) + "=" + v["value"] for v in items)
                + "。本次查询不修改长期记忆。"
            )
            if items
            else "目前没有有效的已保存充电偏好。已删除或过期的旧值不恢复。"
        )
    return "已取得本次受控工具结果：" + json.dumps(data, ensure_ascii=False, default=str)
