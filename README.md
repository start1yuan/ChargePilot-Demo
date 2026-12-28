# ChargePilot · 充电服务智能体

输入充电预算、距离和接口偏好，比较候选站点，再决定是否预约。ChargePilot 把查询、审批、执行和回执放在同一个工作台里，让用户看得见助手查了什么、改了什么，以及哪些操作还在等确认。

**Python 3.12 · FastAPI · LangGraph · SQLAlchemy · React · TypeScript**

[功能演示](#功能演示)　/　[故障恢复](#故障恢复)　/　[评测结果](#评测结果)　/　[本地运行](#本地运行)

![AI 充电助手查询已保存的偏好，右侧显示计划、工具调用与结果，业务提交为零](docs/images/chat.png)

> “查询我保存的快慢充偏好，明确说出当前偏好，不要发起预约。”
>
> 右侧时间线记录了偏好查询。助手读到直流快充偏好后结束任务，业务提交为 **0 项**。即使用户已经保存偏好，预约仍需单独确认。

## 功能演示

| 用户想做什么 | 界面与后端如何配合 |
| --- | --- |
| 比较充电方案 | 按接口、距离和预算筛选模拟站点，比较充电 20 kWh 的预计费用、距离与功率。 |
| 预约或取消 | 助手生成待确认的操作，后端校验用户、参数和审批状态。每次确认只对当前操作有效。 |
| 核对账单 | 查看模拟额度、预约冻结与待还金额，打开明细核对费用，遇到异常可申请退款或创建工单。 |
| 查询服务规则 | 用 BM25 和向量检索召回业务手册片段，融合排序后检查证据是否支持回答。 |
| 断线后继续 | 前端用 SSE 展示工具执行进度，重新连接时从事件序号继续读取。已提交操作可查询原回执。 |

### 账单与预约

![模拟信用账户，展示冻结额度、待还款、账单明细与售后入口](docs/images/bill.png)

<details>
<summary><strong>展开查看公开历史交易与数据来源</strong></summary>

![匿名历史交易列表，含站点、时间、电量、电费和服务费](docs/images/history.png)

截图来自本地运行的开发实例，导入了 1,000 个匿名站点和 50,000 条历史交易。数据经清洗、抽样，来源为 Wang 等人的 [Figshare v2 数据集](https://doi.org/10.6084/m9.figshare.31952289.v2)，采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可。

公开数据没有精确坐标和用户身份。空间查询、预约、信用额度和支付使用独立模拟数据，不连接真实充电桩、资金或征信服务。
</details>

## 故障恢复

**如果预约已经写入数据库，进程却在回复用户前崩溃，重试会再下一单吗？**

1. **执行前**，将本次写操作和用户确认绑定。工作进程持有租约，过期进程不能继续写入。
2. **提交时**，在同一事务里保存业务结果和幂等记录，为这次操作留下稳定的操作 ID 与回执。
3. **恢复时**，从检查点继续执行，按原操作 ID 查询回执。已成功的操作复用结果，界面分别显示业务提交状态与回答状态。

[查看写操作定义](backend/app/agent/writes.py) · [查看运行时](backend/app/agent/runtime.py) · [查看崩溃恢复测试](tests/test_harness.py)

### 从哪里开始读代码

| 模块 | 入口 | 关注点 |
| --- | --- | --- |
| 对话与进度 | [Chat.tsx](frontend/src/business/Chat.tsx) · [runs.py](backend/app/api/runs.py) | 任务提交、事件重连、单次审批 |
| Agent 编排 | [graph.py](backend/app/agent/graph.py) · [journal.py](backend/app/agent/journal.py) | 模型与工具路由、调用记录、恢复 |
| 证据与记忆 | [context.py](backend/app/knowledge/context.py) · [rag.py](backend/app/knowledge/rag.py) · [evidence.py](backend/app/knowledge/evidence.py) | 上下文预算、混合检索、证据选择 |
| 交易规则 | [service.py](backend/app/domain/service.py) · [pricing.py](backend/app/domain/pricing.py) | 资源归属、事务、费用计算 |

## 评测结果

以下为开发阶段的真实模型实验。评分结合数据库状态、执行轨迹和引用证据，业务操作均为模拟。

| 实验 | 结果 | 如何理解 |
| --- | --- | --- |
| 历史回归 | **145 / 150** | 同一代码、题集与评分版本分两批执行，分别通过 91/92 与 54/58。 |
| 冻结未见集 | **83 / 100** | 其中检索问答仅通过 10/24。面对新问法，主要问题是证据覆盖不全。 |
| 架构对照 | **24 / 36 → 36 / 36** | 在同一模型、同一组开发题上更换执行框架。该组包含已知失败案例，不能外推为整体准确率。 |

公开版包含业务与故障恢复测试，不含真实模型批次日志。下方离线测试验证程序行为，不复现上表的模型分数。

## 本地运行

准备 Python 3.12、uv 和 Node.js 22.12+。在项目根目录执行以下命令，使用 SQLite 和本地模拟账户。

~~~sh
uv sync --locked
uv run --locked python -m scripts.init_local_env
uv run --locked alembic upgrade head
uv run --locked python -m scripts.seed_business_data
uv run --locked uvicorn backend.app.main:app --host 127.0.0.1 --port 8010
~~~

另开一个终端启动前端。

~~~sh
cd frontend
npm ci
npm run dev
~~~

打开 [本地工作台](http://127.0.0.1:5180/)，在登录窗口选择「填入演示账号」，进入「模拟空间演示」。默认创建 12 个模拟站点，不附带截图中的公开历史数据、模型密钥或历史会话。使用真实模型需自行配置服务，可能产生费用。

**离线验证**　在项目根目录运行以下命令。测试使用隔离数据库与脚本模型，无需调用付费 API。

~~~sh
uv run --locked python -m pytest -q
uv run --locked python -m pytest tests/test_harness.py -k hard_crash -q
~~~

本次验证覆盖 SQLite 本地模式。PostgreSQL/PostGIS、Redis 和 Qdrant 服务端的集成验证仍待完成。
