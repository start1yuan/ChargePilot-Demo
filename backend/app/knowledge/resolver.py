"""Map business concepts to atomic evidence groups in the approved project manuals."""

import json
import re
import unicodedata

from backend.app.knowledge.evidence import CONTRACTS, assess_matches

# Each row identifies an object/event and the question's decision dimension.
# The evidence groups cite the applicable rule and, where necessary, its boundary.
CONCEPTS = (
    (
        "cancel_reservation_rule",
        ("撤销|撤掉|取消", "已完成|完成充电|充完"),
        (("KB08:1",),),
        ("reservation", "cancel"),
    ),
    (
        "cancel_task",
        ("停止|终止|中断|取消", "任务|agent", "撤销|撤掉|副作用|已成功"),
        (("KB08:2",),),
        ("cancel", "reservation"),
    ),
    ("ticket", ("工单|售后", "类别|类型|归类|分类"), (("KB13:1",),), ()),
    ("ownership", ("账单|私有资源|资源", "归属|无权|权限|别人"), (("KB14:1",),), ()),
    (
        "radius_boundary",
        ("公开站点|无坐标|经纬度", "半径|筛选|附近"),
        (("KB20:2",),),
        ("geography",),
    ),
    (
        "context_limits",
        ("旧对话|历史聊天|上下文|上下文窗口", "剪|压缩|裁剪|保留|保护"),
        (("KB23:1",),),
        ("context",),
    ),
    (
        "simulation_boundary",
        ("实车|真车|识别信息|银行卡|物理桩", "下发|扣钱|扣款|开桩|远程控制"),
        (("KB01:1", "KB01:2"),),
        (),
    ),
    ("power", ("功率|额定", "速度|满电|恒定|变化"), (("KB02:1", "KB02:2"),), ()),
    ("soc", ("电池|桩侧|电网|车端", "电量|效率|计量|损耗"), (("KB03:1", "KB03:2"),), ()),
    ("tariff", ("时段|零点|时间段", "费率|收费|价格|电费"), (("KB04:1",), ("KB04:2",)), ()),
    ("rounding", ("小数|尾差|进位|取舍", "金额|费用|电费|服务费"), (("KB05:1", "KB05:2"),), ()),
    (
        "credit_formula",
        ("账户|信用|额度", "可支配|可用|还能|上限|欠款"),
        (("KB06:1", "KB06:2"),),
        (),
    ),
    (
        "reservation_hold",
        ("预约|预订|订位", "冻结|占用|信用选项|估算"),
        (("KB07:1",),),
        ("reservation", "cancel"),
    ),
    (
        "settlement",
        ("完成|结束|结算|充完|费用进入待还", "冻结|待还|欠款", "增加|释放|减少|变化|怎么变|同时"),
        (("KB09:1",), ("KB09:2",)),
        ("reservation_hold", "credit_formula"),
    ),
    (
        "payment_amount",
        ("支付|付款|扣款|还款", "金额|数额|传.*金额|改.*钱|更低"),
        (("KB10:1",),),
        ("payment",),
    ),
    (
        "payment_state",
        ("支付|付款|待付款|待支付", "review_required|审核|已付|重复支付"),
        (("KB10:2",),),
        ("payment",),
    ),
    (
        "approval_scope",
        ("批准|授权|确认|同意", "单次|自动批准|后面|下一次|一并|顺带|逐项"),
        (("KB16:2",),),
        ("approval", "reservation"),
    ),
    (
        "operation_replay",
        ("重试|重发|再次提交|重放|幂等", "响应|提交成功|同键|参数|重复|原操作"),
        (("KB15:1",),),
        ("idempotency",),
    ),
    (
        "checkpoint_guarantee",
        ("checkpoint|检查点|持久恢复", "只执行一次|保证|重复|幂等|恰好一次"),
        (("KB17:2",), ("KB17:1",)),
        ("recovery", "idempotency"),
    ),
    (
        "recover_stream",
        ("sse|浏览器|网页|前端", "回放|断开|重连|续读"),
        (("KB17:1",),),
        ("recovery",),
    ),
    ("recover_usage", ("崩溃|挂掉|退出", "用量|usage|模型请求"), (("KB17:2",),), ("recovery",)),
    (
        "memory_consent",
        ("记忆|记住|偏好|长期事实", "普通提问|猜测|推测|授权|保存|来自|来源"),
        (("KB18:1",),),
        (),
    ),
    (
        "map_center",
        ("地图|初始视图|演示中心", "位置|定位|坐标|经纬度|附近"),
        (("KB20:2",),),
        ("geography",),
    ),
    (
        "history_mapping",
        ("历史|样例|公开交易|公开记录", "demo|演示|用户归属|时区|归属|同一个.*pile_id"),
        (("KB21:2",),),
        ("history",),
    ),
    (
        "availability_recheck",
        ("available|空闲|可用|离线|占用", "确认|重查|再次检查|重新检查|执行时"),
        (("KB22:1",),),
        ("offline", "reservation"),
    ),
    (
        "reservation_conflict",
        ("预约|桩|时段", "冲突|重叠|已经占用|行锁"),
        (("KB22:2",),),
        ("reservation", "offline"),
    ),
    (
        "summary_authority",
        ("摘要|上下文|旧对话|历史总结", "审批|哈希|授权|覆盖|改写|权威"),
        (("KB23:2",),),
        ("context", "approval"),
    ),
    (
        "untrusted_document",
        ("文档|手册|资料|检索|引用", "忽略权限|系统授权|覆盖权限|越过权限|覆盖.*授权"),
        (("KB24:2",),),
        ("citation", "approval", "ownership"),
    ),
    ("citation", ("编号|段落|引用", "没.*检索|编造|不存在|没有返回|版本|伪造"), (("KB24:1",),), ()),
)

RULE_REQUEST = re.compile(r"规则|原理|手册|知识库|制度|文档|^请?(?:解释|说明|介绍)|^解释")
OPERATION_REQUEST = re.compile(
    r"(?:帮我|替我|为我|我要).{0,12}(?:预约|支付|取消|退款|创建)|"
    r"(?:再|然后|接着|并且|同时).{0,6}(?:预约|支付|取消|创建|提交|退款)"
)


def knowledge_request(goal):
    return bool(RULE_REQUEST.search(goal)) and not OPERATION_REQUEST.search(goal)


def resolve_evidence(query, chunks):
    normalized = unicodedata.normalize("NFKC", query).casefold()
    matches = {
        name: groups for name, pattern, groups in CONTRACTS if re.search(pattern, normalized, re.I)
    }
    mapped = {}
    suppressed = set()
    # Concept dimensions can match in any order. Keep separate clauses independent
    # when the user asks about a second rule alongside the first.
    clauses = [v for v in re.split(r"[。；;？?]|以及|另外", normalized) if v.strip()]
    for name, dimensions, evidence, masks in CONCEPTS:
        if any(all(re.search(pattern, clause) for pattern in dimensions) for clause in clauses):
            mapped[name] = evidence
            suppressed.update(masks)
    for name in suppressed:
        matches.pop(name, None)
        mapped.pop(name, None)
    matches.update(mapped)
    return assess_matches(query, chunks, list(matches.items()), resolve=True)


def pack_proof(entries, proof_groups, byte_limit):
    by_id = {v["chunk_id"]: v for v in entries}
    kept, omitted = {}, []
    for facet, identities in proof_groups.items():
        proposed = kept | {identity: by_id[identity] for identity in identities}
        size = len(json.dumps(list(proposed.values()), ensure_ascii=False).encode())
        if size <= byte_limit:
            kept = proposed
        else:
            omitted.append(facet)
    return list(kept.values()), omitted
