"""Finite-corpus evidence contracts, not a universal semantic entailment model."""

import hashlib
import re
from functools import lru_cache

VERSION = "evidence-v3-harness-20261205-r3"
# Each group is a required evidence aspect. Alternatives within a group are allowed.
CONTRACTS = [
    (
        "simulation_boundary",
        r"真实银行卡|真的扣|真实银行|真实充电桩|命令真实",
        [["KB01:1", "KB01:2"]],
    ),
    ("power", r"额定功率|恒功率|全程.*速度|120kW", [["KB02:1", "KB02:2"]]),
    ("soc", r"SOC|充电效率|电池容量|电网电量.*效率", [["KB03:1", "KB03:2"]]),
    ("tariff", r"分时|峰谷|低谷|跨午夜|跨日|跨天|22点.*23点", [["KB04:1"], ["KB04:2"]]),
    ("rounding", r"四舍五入|舍入|取整", [["KB05:1", "KB05:2"]]),
    ("credit_formula", r"可用额度|可用信用|冻结.*待还|上限.*冻结", [["KB06:1", "KB06:2"]]),
    (
        "reservation",
        r"预约.*(?:条件|规则|时区|提案|审批|人工确认|绕过)|提案.*冻结",
        [["KB07:1", "KB07:2"]],
    ),
    ("cancel", r"取消|释放冻结", [["KB08:1"]]),
    ("cancel_task", r"取消.*任务|停止.*任务|任务.*取消", [["KB08:2"]]),
    ("settlement", r"结算|冻结转待还", [["KB09:1", "KB09:2"]]),
    ("payment", r"后端账单|还款|支付金额", [["KB10:1", "KB10:2"]]),
    ("bill", r"分项|异常账单|差额|账单.*(?:拆分|构成|核对)", [["KB11:1"], ["KB11:2"]]),
    (
        "refund",
        r"退款(?:申请|流程|规则|条件|到账)|(?:申请|发起|提交|未支付|已支付).{0,10}退款|退款.*(?:立刻|立即|多久|什么时候)",
        [["KB12:1"], ["KB12:2"]],
    ),
    ("ticket", r"工单.*类别|售后.*分类", [["KB13:1", "KB13:2"]]),
    ("ticket_status", r"工单.*(?:open|状态)|open.*(?:状态|表示|工单)", [["KB13:2"]]),
    ("ownership", r"他人账单|资源不存在|404|越权", [["KB14:1", "KB14:2"]]),
    ("idempotency", r"幂等|operation_id|重复确认", [["KB15:1", "KB15:2"]]),
    ("approval", r"审批|人工确认", [["KB16:1"], ["KB16:2"]]),
    # The idempotency manual explains stable operation IDs. Only the recovery manual
    # describes checkpoint guarantees, lost model usage, and event replay.
    ("recovery", r"Checkpoint|崩溃|重启|断点", [["KB17:1", "KB17:2"]]),
    ("memory_consent", r"记住|普通聊天.*偏好|保存.*偏好", [["KB18:1", "KB18:2"]]),
    ("memory_delete", r"删除.*(?:偏好|记忆)|旧向量|旧摘要", [["KB19:1"]]),
    ("chat_retention_boundary", r"原始聊天|删除.*聊天|彻底遗忘", [["KB19:2"]]),
    ("geography", r"网格|精确坐标|经纬度", [["KB20:1", "KB20:2"]]),
    ("history", r"公开历史|个人订单", [["KB21:1", "KB21:2"]]),
    ("offline", r"离线|缓存.*空闲", [["KB22:1", "KB22:2"]]),
    ("context", r"摘要.*(?:授权|事实)|上下文.*裁剪", [["KB23:1", "KB23:2"]]),
    ("citation", r"引用.*(?:伪造|版本|规范)|来源.*伪造", [["KB24:1", "KB24:2"]]),
]
MISSING = [
    ("逾期罚息与利率", r"罚息|逾期.*利率|滞纳金"),
    ("设备协议与告警码", r"OCPP|协议版本|哪版.*协议|告警码"),
    ("赔偿与服务等级承诺", r"赔偿|SLA|99\.99|吞吐|QPS"),
    (
        "精确保留期限与自动擦除",
        r"保存.*(?:多少|几)天|保留.*(?:多少|几)天|何时.*(?:永久|自动)|自动.*擦除",
    ),
    ("真实发票与税务条款", r"发票|税率|开票"),
    ("未定义的自动执行规则", r"自动续约|自动扣款|超时.*自动.*(?:取消|释放)|每.*扫描"),
]


@lru_cache(maxsize=1)
def approved_sources():
    # Contracts refer to reviewed repository manuals, not arbitrary rows carrying a KB ID.
    from backend.app.core.settings import ROOT
    from backend.app.knowledge.rag import parse_markdown

    return {
        c["id"]: c
        for p in sorted((ROOT / "knowledge/manuals").glob("*.md"))
        for c in parse_markdown(p)
    }


def assess(query, chunks):
    matched = [
        (name, groups) for name, pattern, groups in CONTRACTS if re.search(pattern, query, re.I)
    ]
    return assess_matches(query, chunks, matched)


def approved_chunk(chunk, sources):
    original = sources.get(chunk["id"], {})
    return (
        chunk["status"] == "active"
        and chunk["version"] == original.get("version")
        and chunk["content_hash"] == original.get("content_hash")
        and chunk["content_hash"] == hashlib.sha256(chunk["content"].encode()).hexdigest()
        and chunk["scope"] == original.get("scope")
        and chunk.get("metadata_json", {}).get("simulated") is True
    )


def assess_matches(query, chunks, matched, *, resolve=False):
    missing = [name for name, pattern in MISSING if re.search(pattern, query, re.I)]
    supported, chosen = [], {}
    proof = {}
    conflicts = []
    sources = approved_sources()
    valid = {c["id"]: c for c in chunks if approved_chunk(c, sources)}
    for name, groups in matched:
        selected = []
        for group in groups:
            item = next((c for key, c in valid.items() if key in group), None)
            if item:
                selected.append(item)
            else:
                if any(c["id"] in group and c["version"] != "v1" for c in chunks):
                    conflicts.append(name)
                break
        if len(selected) == len(groups):
            supported.append(name)
            chosen.update({c["id"]: c for c in selected})
            proof[name] = list(dict.fromkeys(c["id"] for c in selected))
        else:
            missing.append(name)
    years = re.findall(r"(?:现行|最新|适用|生效).{0,5}(20\d{2})", query)
    if years and any(y != "2026" for y in years):
        missing.append("所要求时效的版本依据")
        supported, chosen, proof = [], {}, {}
    if not matched and not missing:
        missing.append("当前问题的对象、条件和具体规则")
    state = "partial" if supported and missing else "sufficient" if supported else "insufficient"
    result = {
        "version": VERSION,
        "status": state,
        "supported_facets": supported,
        "missing_facets": sorted(set(missing)),
        "version_conflicts": conflicts,
        "items": list(chosen.values()),
        "scope": "authored simulated manual facets; unrecognized questions conservatively abstain",
    }
    if resolve:
        result.update(
            version="evidence-resolver-v1",
            proof_groups=proof,
            matched_facets=[name for name, _ in matched],
        )
    return result


def grounded_answer(assessment):
    parts = []
    for c in assessment["items"]:
        content = c["content"].split("\n", 1)[-1].strip()
        if "proof_groups" in assessment:
            content = re.sub(r"\[(KB\d{2}:\d+@[^\]]+)\]", r"（示例编号 \1）", content)
        parts.append(content + " " + c["citation"])
    if assessment["missing_facets"]:
        parts.append(
            "现有项目资料缺少“"
            + "、".join(assessment["missing_facets"])
            + "”的原文依据，无法确认；不能据此补造数值、期限或承诺。"
        )
    return "\n\n".join(parts)
