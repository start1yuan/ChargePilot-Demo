import { lazy, Suspense, useEffect, useState } from 'react';
import { Alert, Button, ConfigProvider, Empty, Menu, Table, Tag, message } from 'antd';
import {
  ApiOutlined, AppstoreOutlined, BookOutlined, CheckCircleFilled, CopyOutlined,
  DashboardOutlined, DeploymentUnitOutlined, ExperimentOutlined, ThunderboltFilled,
  ReloadOutlined, SafetyCertificateOutlined, DatabaseOutlined, EnvironmentOutlined, HistoryOutlined, WalletOutlined,
} from '@ant-design/icons';

const Workspace = lazy(() => import('./business/Workspace'));
const Chat = lazy(() => import('./business/Chat'));
const Knowledge = lazy(() => import('./business/Knowledge'));

type Health = { status: string; components: Record<string, {
  status: string; dialect?: string; revision?: string; code?: string; postgis?: string;
}> };
type Meta = {
  stage: string; version: string; model: string; llm_configured: boolean; storage: string;
  capabilities: { name: string; stage: string; available: boolean; note?: string }[];
};
type Page = 'overview' | 'capabilities' | 'guide' | 'stations' | 'history' | 'billing' | 'agent' | 'knowledge';
const stages = [
  ['S0', '工程基础', '环境、依赖与原生循环'], ['S1', '充电服务', '站点、预约与模拟账单'],
  ['S2', '智能规划', '单 Agent 与流式交互'], ['S3', '可靠执行', '审批、幂等与断点恢复'],
  ['S4', '记忆与上下文', '偏好管理与事实保留'], ['S5', '知识与工具', 'Hybrid RAG、MCP、Skills'],
  ['S6', '评测与交付', 'Benchmark、Trace 与演示'],
];

async function getJson<T>(path: string): Promise<T> {
  const r = await fetch(path, { signal: AbortSignal.timeout(6000), cache: 'no-store' });
  if (!r.ok && r.status !== 503) throw new Error(`HTTP ${r.status}`);
  return r.json() as Promise<T>;
}

export default function App() {
  const [page, setPage] = useState<Page>('stations');
  const [meta, setMeta] = useState<Meta | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [loading, setLoading] = useState(false);
  const [checked, setChecked] = useState('尚未检查');
  const [error, setError] = useState(false);
  const [toast, context] = message.useMessage();
  async function refresh() {
    setLoading(true);
    const [m, h] = await Promise.allSettled([
      getJson<Meta>('/api/meta'), getJson<Health>('/api/health/ready'),
    ]);
    setMeta(m.status === 'fulfilled' ? m.value : null);
    setHealth(h.status === 'fulfilled' ? h.value : null);
    setError(m.status === 'rejected' || h.status === 'rejected');
    setChecked(new Date().toLocaleTimeString('zh-CN', { hour12: false }));
    setLoading(false);
  }
  useEffect(() => { void refresh(); }, []);
  async function copy(command: string) {
    try { await navigator.clipboard.writeText(command); void toast.success('命令已复制'); }
    catch { void toast.info('请直接选中并复制下方命令'); }
  }
  const online = Boolean(meta);
  const statusText = (status?: string) => status === 'ok' ? '连接正常'
    : status === 'not_configured' ? '未配置' : status === 'error' ? '连接异常' : '尚未连接';
  const rows = [
    { key: 'api', icon: <ApiOutlined />, title: 'API 服务', subtitle: 'FastAPI',
      status: online ? 'ok' : undefined, detail: meta ? `v${meta.version} · ${meta.stage}` : '等待后端连接' },
    { key: 'database', icon: <DatabaseOutlined />, title: '业务数据库',
      subtitle: health?.components.database?.dialect === 'sqlite' ? 'SQLite · 本地 smoke' : 'PostgreSQL / PostGIS',
      status: health?.components.database?.status,
      detail: health?.components.database?.revision ?? '等待迁移或连接' },
    { key: 'redis', icon: <DeploymentUnitOutlined />, title: '会话缓存', subtitle: 'Redis',
      status: health?.components.redis?.status, detail: '可选 TTL 会话缓存；不可用时回退 SQL' },
    { key: 'qdrant', icon: <AppstoreOutlined />, title: '向量检索', subtitle: 'Qdrant',
      status: health?.components.qdrant?.status, detail: '服务端连接状态；本地索引另行验证' },
  ];
  return <ConfigProvider><div className="shell">{context}
    <aside className="sidebar">
      <a className="brand" href="#" aria-label="ChargePilot 工程总览" onClick={(e) => { e.preventDefault(); setPage('overview'); }}>
        <span className="brand-icon"><ThunderboltFilled /></span><span>Charge<span className="pilot">Pilot</span></span>
      </a>
      <div className="workspace-label">新能源充电智能体平台</div>
      <div className="nav-label">工作空间</div>
      <Menu selectedKeys={[page]} onClick={({ key }) => setPage(key as Page)} items={[
        { key: 'stations', icon: <EnvironmentOutlined />, label: '充电站与地图', title: '充电站与地图' },
        { key: 'history', icon: <HistoryOutlined />, label: '公开历史交易', title: '公开历史交易' },
        { key: 'billing', icon: <WalletOutlined />, label: '账单与预约', title: '账单与预约' },
        { key: 'agent', icon: <ExperimentOutlined />, label: 'AI 充电助手', title: 'AI 充电助手' },
        { key: 'knowledge', icon: <BookOutlined />, label: '记忆、知识与测评', title: '记忆、知识与测评' },
        { key: 'overview', icon: <DashboardOutlined />, label: '工程总览', title: '工程总览' },
        { key: 'capabilities', icon: <DeploymentUnitOutlined />, label: '能力与路线', title: '能力与路线' },
        { key: 'guide', icon: <BookOutlined />, label: '开发入口', title: '开发入口' },
      ]} />
      <div className="nav-label future-label">产品模块 · 后续阶段</div>
      <div className="future-nav"><span>知识与专家 Agent</span><small>S5</small></div>
      <div className="future-nav"><span>正式中间件与监控</span><small>S6</small></div>
      <div className="sidebar-bottom"><SafetyCertificateOutlined /><div>模拟业务环境<small>不连接真实支付与充电桩</small></div></div>
    </aside>
    <div className="main-shell">
      <header><span>工作空间 <span className="breadcrumb">/ {{overview:'工程总览',guide:'开发入口',capabilities:'能力与路线',stations:'充电站与地图',history:'公开历史交易',billing:'账单与预约',agent:'AI 充电助手',knowledge:'记忆、知识与测评'}[page]}</span></span>
        <div className="header-right"><Tag color="green">LOCAL DEVELOPMENT</Tag><span className="avatar">CP</span></div>
      </header>
      <main>
        {(page==='stations'||page==='history'||page==='billing')&&<Suspense fallback={<p>正在加载业务工作台…</p>}><Workspace section={page}/></Suspense>}
        {page==='agent'&&<Suspense fallback={<p>正在加载Agent工作台…</p>}><Chat onGoBilling={()=>setPage('billing')}/></Suspense>}
        {page==='knowledge'&&<Suspense fallback={<p>正在加载记忆与知识…</p>}><Knowledge onGoBilling={()=>setPage('billing')}/></Suspense>}
        {(page==='overview'||page==='guide'||page==='capabilities')&&<div className="page-heading"><div><div className="eyebrow">CHARGEPILOT WORKSPACE</div>
          <h1>{page === 'overview' ? '从可靠执行，开始每一次充电' : page === 'guide' ? '让工程可运行，也可验证' : '沿着可验证的路线，逐步交付'}</h1>
          <p>新能源充电与模拟信用支付 · 具有明确边界的领域智能体</p></div>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>刷新状态</Button>
        </div>}
        {error && <Alert type="error" showIcon title="暂时无法连接后端服务" description="请启动 API 并完成数据库迁移，然后点击刷新。页面不会用静态结果代替服务响应。" />}
        {page === 'overview' && <>
          <section className="hero"><div className="hero-copy"><span className="hero-label">S4 / MEMORY & KNOWLEDGE</span>
            <h2>用真实数据，构建可靠业务。</h2><p>公开历史交易与独立模拟业务已经接入。<br />正式数据库架构保留，服务状态与验证缺口清晰呈现。</p>
            <Button className="hero-button" onClick={() => setPage('guide')}>查看开发入口</Button>
          </div><div className="energy-graphic" aria-hidden="true"><div className="orbit orbit-one" /><div className="orbit orbit-two" /><div className="energy-core"><ThunderboltFilled /></div><span className="graphic-caption">CONTROLLED · TRACEABLE · STREAMING</span></div></section>
          <div className="section-heading"><h2>运行环境</h2><span>最近检查 {checked}</span></div>
          <div className="service-grid">{rows.map(r => <section className="service-card" key={r.key}>
            <div className="service-top"><span className="service-icon">{r.icon}</span><Tag color={r.status === 'ok' ? 'green' : r.status === 'error' ? 'red' : 'default'}>{statusText(r.status)}</Tag></div>
            <h3>{r.title}</h3><p>{r.subtitle}</p><div className="service-detail">{r.detail}</div>
          </section>)}</div>
          <div className="bottom-grid"><section className="panel"><div className="panel-title"><h2>模型连接</h2><ExperimentOutlined /></div>
            <div className="model-row"><div className="model-mark">D</div><div><strong>{meta?.model ?? '等待 API 配置'}</strong><p>OpenAI Compatible · DeepSeek</p></div></div>
            <div className="model-note">{meta?.llm_configured ? <><CheckCircleFilled /> 后端已读取模型凭据</> : '未检测到模型凭据'}</div>
            <p className="muted">凭据已配置不代表 API 验证通过。真实调用结果保存在独立实验报告中，页面刷新不会产生模型费用。</p>
          </section><section className="panel"><div className="panel-title"><h2>当前交付范围</h2><Tag>S4 + RAG</Tag></div>
            <p className="scope-intro">可恢复业务、跨会话偏好与有引用的知识问答</p><ul className="scope-list"><li>偏好查看、修改、删除与用户隔离</li><li>混合检索、原文证据与实际测评报告</li><li>正式 PostGIS 路径待真实环境验收</li></ul>
            <Button type="link" onClick={() => setPage('capabilities')}>查看后续阶段</Button>
          </section></div>
        </>}
        {page === 'capabilities' && <>
          <Alert showIcon type="info" title="逐阶段交付" description="业务、审批恢复、Memory/Context 和本地 Hybrid RAG 已接入，业务题测评使用真实模型。正式 PostgreSQL/PostGIS、Redis、Qdrant 服务端验收以及 MCP/专家子图仍待完成。" />
          <section className="panel capability-table">{meta ? <Table pagination={false} rowKey="name" dataSource={meta.capabilities} columns={[
            { title: '能力', dataIndex: 'name' }, { title: '阶段', dataIndex: 'stage' },
            { title: '界面状态', render: (_, r: Meta['capabilities'][number]) => <Tag color={r.available ? 'green' : 'default'}>{r.available ? '已接入' : r.note ? '独立实验' : '待开发'}</Tag> },
          ]} /> : <Empty description="连接 API 后显示能力清单" />}</section>
          <div className="roadmap">{stages.map(([n, title, desc]) => <div className={`roadmap-item ${n === 'S4' ? 'active' : ''}`} key={n}><span>{n}</span><div><h3>{title}</h3><p>{desc}</p></div><Tag>{n === 'S4' ? '本地验证' : (n==='S5'||n==='S6')?'部分接入':'成果保留'}</Tag></div>)}</div>
        </>}
        {page === 'guide' && <>
          <Alert type="warning" showIcon title="完整架构按阶段推进" description="模拟账户、预约、账单和公开历史数据已接入。SQLite 为备用开发；CPU 向量与嵌入式 Qdrant 已验证，PostGIS、Redis 和 Qdrant 服务端需分别验收。" />
          <section className="panel guide"><h2>本地验证入口</h2><p>在仓库根目录执行。真实模型实验使用后端环境变量，并受预算限制。</p>{[
            ['数据库迁移', 'uv run --locked alembic upgrade head'], ['后端服务', 'uv run --locked uvicorn backend.app.main:app --host 127.0.0.1 --port 8010'],
            ['原生 Agent Loop', 'uv run --locked python -m experiments.native_loop'], ['兼容性实验预算预览', 'uv run --locked python -m scripts.probe_models --dry-run'],
            ['真实模型兼容性验证', 'uv run --locked python -m scripts.probe_models'], ['回归测试', 'uv run --locked pytest -q'],
          ].map(([label, command]) => <div className="command-row" key={label}><div className="command-label">{label}</div><div className="code-row"><code>{command}</code><Button aria-label={`复制${label}命令`} icon={<CopyOutlined />} onClick={() => void copy(command)} /></div></div>)}
            <Button href="/api/docs" target="_blank" icon={<ApiOutlined />}>打开 API 文档</Button>
          </section>
        </>}
        <footer><span>ChargePilot <span className="footer-dot">·</span> 能解释，也能验证。</span><span>S4 / 明确偏好 · 知识证据 · 实际测评</span></footer>
      </main>
    </div>
  </div></ConfigProvider>;
}
