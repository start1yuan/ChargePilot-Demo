import { lazy, Suspense, useEffect, useState } from 'react';
import { Alert, Button, Descriptions, Drawer, Empty, Form, Input, InputNumber, Modal, Popconfirm, Segmented, Select, Space, Spin, Statistic, Switch, Table, Tabs, Tag, message } from 'antd';
import { EnvironmentOutlined, HistoryOutlined, LoginOutlined, ReloadOutlined, ThunderboltFilled, WalletOutlined } from '@ant-design/icons';
import { api, explain, token, write } from './api';
import './product.css';

const StationMap = lazy(() => import('./StationMap'));
export type Station = { id: string; display_name: string; source_id: string; source: string; simulated: boolean; geocoding: string | null; construction_site: string; station_total_power_kw: string; charging_gun_num: number; dc_charging_gun_num: number; ac_charging_gun_num: number; latitude: string | null; longitude: string | null; coordinate_status: string; counts_inconsistent: boolean; distance_m?: number };
type Pile = { id: string; observed_max_power_kw: string; equipment_classification: string; status: string; simulated: boolean };
type Detail = { station: Station; piles: Pile[]; tariff: { version: string; service_fee_per_kwh: string } | null };
type User = { id: string; username: string; role: string };
type Summary = { public_stations: number; simulated_stations: number; historical_transactions: number; history_date_range: string[]; license: string };
type HistoryRow = { id: string; station_id: string; pile_id: string; charge_start_time: string; charge_end_time: string; total_elec_kwh: string; total_elec_fee: string; total_service_fee: string; total_fee: string; quality_flags: string[] };
type Credit = { limit_amount: string; held_amount: string; outstanding_amount: string; available_amount: string };
type Bill = { id: string; energy_fee: string; service_fee: string; total_fee: string; status: string; created_at: string };
type Reservation = { id: string; pile_id: string; starts_at: string; estimated_total: string; credit_held: string; status: string };
type Estimate = { energy_kwh: string; total_fee: string; energy_fee: string; service_fee: string; duration_seconds: number; starts_at: string; ends_at: string; assumption: string; intervals: { starts_at: string; ends_at: string; energy_kwh: string; price_per_kwh: string; energy_fee: string }[] };
type ServiceItem = { id: string; order_id: string; status: string; category?: string; reason?: string; amount?: string };
type Recommendation = {station_id:string;pile_id:string;display_name:string;total_fee:string;duration_seconds:number;distance_m:number;score:number};
const currency = (v: string | number) => `¥${Number(v).toFixed(2)}`;
const localTime = (s: string) => new Date(s).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
const initialStart = () => { const d = new Date(Date.now() + 3600000); return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16); };
const stateName: Record<string, string> = { reserved:'待模拟充电', completed:'已模拟完成', cancelled:'已取消', unpaid:'待模拟还款', paid:'已模拟支付', review_required:'账单待核查', requested:'申请待处理', open:'工单处理中' };

export default function Workspace({ section }: { section: 'stations' | 'history' | 'billing' }) {
  const [toast, context] = message.useMessage();
  const [user, setUser] = useState<User | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [loginOpen, setLoginOpen] = useState(false);
  const [register, setRegister] = useState(false);
  const [authBusy, setAuthBusy] = useState(false);
  const [authForm] = Form.useForm();
  const [source, setSource] = useState('public');
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('all');
  const [nearby, setNearby] = useState(false);
  const [stations, setStations] = useState<Station[]>([]);
  const [stationTotal, setStationTotal] = useState(0);
  const [stationPage, setStationPage] = useState(1);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [history, setHistory] = useState<HistoryRow[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyMode, setHistoryMode] = useState('public');
  const [historyStation, setHistoryStation] = useState<string | null>(null);
  const [historicalBill, setHistoricalBill] = useState<{ transaction: HistoryRow; analysis: { conclusion: string; average_electricity_price: string; quality_flags: string[] } } | null>(null);
  const [credit, setCredit] = useState<Credit | null>(null);
  const [bills, setBills] = useState<Bill[]>([]);
  const [reservations, setReservations] = useState<Reservation[]>([]);
  const [services, setServices] = useState<ServiceItem[]>([]);
  const [ledger, setLedger] = useState<{id:string; action:string; amount:string; created_at:string}[]>([]);
  const [selectedPile, setSelectedPile] = useState('');
  const [energy, setEnergy] = useState(20);
  const [startsAt, setStartsAt] = useState(initialStart);
  const [useCredit, setUseCredit] = useState(true);
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  const [operationBusy, setOperationBusy] = useState(false);
  const [billDetail, setBillDetail] = useState<{order:Bill; session:{meter_intervals:Estimate['intervals']}; analysis:{fee_components_match:boolean}} | null>(null);
  const [serviceDialog, setServiceDialog] = useState<{bill:Bill; mode:'ticket'|'refund'} | null>(null);
  const [reason, setReason] = useState('');
  const [category, setCategory] = useState('billing');
  const [revision, setRevision] = useState(0);
  const [recommendations, setRecommendations] = useState<Recommendation[]>([]);

  useEffect(() => { api<Summary>('/data/summary').then(setSummary).catch(e=>setError(explain(e))); if(token()) api<User>('/me').then(setUser).catch(()=>{ sessionStorage.removeItem('chargepilot_token'); }); }, []);
  useEffect(() => {
    if(section !== 'stations') return;
    let active = true;
    setLoading(true); setError('');
    const params = new URLSearchParams({ source, q:search, charging_type:kind, page:String(stationPage), page_size:'20' });
    if(nearby && source==='simulated') { params.set('lat','39.9'); params.set('lon','116.39'); params.set('radius_m','2000'); }
    api<{items:Station[];total:number}>('/stations?'+params).then(r=>{if(active){setStations(r.items);setStationTotal(r.total);}}).catch(e=>{if(active)setError(explain(e));}).finally(()=>{if(active)setLoading(false);});
    return ()=>{active=false;};
  }, [source, search, kind, stationPage, nearby, section, revision]);
  useEffect(() => {
    if(section!=='history' || !user) return;
    setLoading(true); setError('');
    const params = new URLSearchParams({page:String(historyPage),page_size:'20'});
    if(historyStation) params.set('station_id',historyStation);
    api<{items:HistoryRow[];total:number}>(historyMode==='assigned'?'/me/history':'/history?'+params).then(r=>{setHistory(r.items);setHistoryTotal(r.total);}).catch(e=>setError(explain(e))).finally(()=>setLoading(false));
  }, [section, user, historyPage, historyStation, historyMode, revision]);
  useEffect(() => {
    if(section!=='billing' || !user) return;
    setError('');
    Promise.all([api<Credit>('/me/credit'), api<{items:Bill[]}>('/me/bills'), api<{items:Reservation[]}>('/me/reservations'), api<{items:ServiceItem[]}>('/me/tickets'), api<{items:ServiceItem[]}>('/me/refunds'), api<{items:typeof ledger}>('/me/credit/ledger')]).then(([c,b,r,t,f,l])=>{setCredit(c);setBills(b.items);setReservations(r.items);setServices([...t.items,...f.items]);setLedger(l.items);}).catch(e=>setError(explain(e)));
  }, [section, user, revision]);
  useEffect(()=>{setEstimate(null);},[energy,startsAt,selectedPile]);

  async function authenticate(values:{username:string;password:string}) {
    setAuthBusy(true);
    try { const r=await api<{access_token:string;user:User}>(register?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(values)}); sessionStorage.setItem('chargepilot_token',r.access_token); setUser(r.user);setLoginOpen(false);authForm.resetFields();void toast.success(register?'模拟账户已创建':'登录成功'); }
    catch(e){void toast.error(explain(e));} finally {setAuthBusy(false);}
  }
  async function openStation(id:string,pileHint?:string) { try { const d=await api<Detail>('/stations/'+id);setDetail(d);setSelectedPile(pileHint||d.piles.filter(p=>p.simulated&&p.status==='available').sort((a,b)=>Number(b.observed_max_power_kw)-Number(a.observed_max_power_kw))[0]?.id||'');setEstimate(null); } catch(e){void toast.error(explain(e));} }
  async function calculate() {setOperationBusy(true);try {setEstimate(await api<Estimate>('/plans/estimate',{method:'POST',body:JSON.stringify({pile_id:selectedPile,energy_kwh:String(energy),starts_at:new Date(startsAt).toISOString()})}));}catch(e){void toast.error(explain(e));}finally{setOperationBusy(false);}}
  async function reserve() {if(!user){setLoginOpen(true);return;}setOperationBusy(true);try {await write('/reservations',{pile_id:selectedPile,energy_kwh:String(energy),starts_at:new Date(startsAt).toISOString(),use_credit:useCredit,confirmed:true});void toast.success('模拟预约成功，可到账单与预约页查看');setDetail(null);setRevision(v=>v+1);}catch(e){void toast.error(explain(e));}finally{setOperationBusy(false);}}
  async function action(path:string,body:object={confirmed:true}) {setOperationBusy(true);try {await write(path,body);setRevision(v=>v+1);void toast.success('模拟业务操作已保存');return true;}catch(e){void toast.error(explain(e));return false;}finally{setOperationBusy(false);}}
  async function compare() {setOperationBusy(true);try {const r=await api<{items:Recommendation[]}>('/recommendations',{method:'POST',body:JSON.stringify({energy_kwh:String(energy),starts_at:new Date(startsAt).toISOString(),budget:'50',lat:39.9,lon:116.39})});setRecommendations(r.items);if(!r.items.length)void toast.info('当前预算内没有可用模拟方案');}catch(e){void toast.error(explain(e));}finally{setOperationBusy(false);}}
  async function showBill(id:string) {try {setBillDetail(await api('/bills/'+id));}catch(e){void toast.error(explain(e));}}

  const title = section==='stations'?'找到合适的充电方案':section==='history'?'让历史数据，成为决策依据':'每一笔费用，都有清晰来处';
  return <div className="product-workspace">{context}
    <div className="product-heading"><div><span className="eyebrow">CHARGEPILOT / S1</span><h1>{title}</h1><p>{section==='stations'?'公开历史基础设施与模拟充电服务，来源清晰呈现。':section==='history'?'匿名公共交易分析，不代表当前用户的个人订单。':'管理模拟信用账户、预约、账单与售后。'}</p></div>
      <Space>{user?<><Tag color="green">模拟用户 · {user.username}</Tag><Button onClick={()=>{sessionStorage.removeItem('chargepilot_token');setUser(null);setCredit(null);}}>退出</Button></>:<Button type="primary" icon={<LoginOutlined/>} onClick={()=>setLoginOpen(true)}>登录 / 注册</Button>}<Button icon={<ReloadOutlined/>} onClick={()=>setRevision(v=>v+1)} aria-label="刷新业务数据"/></Space>
    </div>
    {error&&<Alert type="error" title={error} showIcon/>}
    <div className="product-stats"><div><EnvironmentOutlined/><Statistic title="已导入公开站点" value={summary?.public_stations??'—'}/><small>匿名网格 · Figshare CC BY 4.0</small></div><div><HistoryOutlined/><Statistic title="已导入历史交易" value={summary?.historical_transactions??'—'}/><small>2025年1月、7月 · 历史记录</small></div><div><ThunderboltFilled/><Statistic title="独立模拟站点" value={summary?.simulated_stations??'—'}/><small>虚拟坐标、费率与实时状态</small></div></div>

    {section==='stations'&&<>
      <section className="panel station-browser"><div className="filter-row"><Segmented value={source} options={[{label:'公开站点',value:'public'},{label:'模拟空间演示',value:'simulated'}]} onChange={v=>{setSource(String(v));setStationPage(1);setNearby(false);}}/>
        <Input.Search placeholder="按匿名站点编号或名称搜索" allowClear onSearch={v=>{setSearch(v);setStationPage(1);}} style={{maxWidth:320}}/>
        <Select value={kind} onChange={v=>{setKind(v);setStationPage(1);}} options={[{label:'全部设备',value:'all'},{label:'支持直流',value:'dc'},{label:'支持交流',value:'ac'}]} style={{minWidth:130}}/>
        {source==='simulated'&&<><span><Switch checked={nearby} onChange={v=>{setNearby(v);setStationPage(1);}}/> 演示中心2km内</span><Button loading={operationBusy} onClick={()=>void compare()}>比较 {energy}kWh 模拟方案</Button></>}
      </div>
      {source==='public'?<Alert showIcon type="info" title="坐标已匿名化，保持数据原貌" description="公开数据只有1km网格编码，没有可核验的经纬度。这里展示真实历史基础设施；模拟空间演示使用独立虚拟站点。"/>:<><Alert type="warning" showIcon title="模拟空间与业务服务" description="标记位置、可用状态、费率和预约均为演示生成。距离为直线距离；未读取你的定位。"/><Suspense fallback={<Spin/>}><StationMap stations={stations}/></Suspense></>}
      {source==='simulated'&&recommendations.length>0&&<div className="recommendations"><h3>预算 ¥50 内的模拟方案 · 费用 / 距离 / 功率加权</h3><Table<Recommendation> rowKey="pile_id" size="small" pagination={false} dataSource={recommendations} scroll={{x:650}} columns={[{title:'方案',dataIndex:'display_name'},{title:'预计费用',dataIndex:'total_fee',render:currency},{title:'恒功率近似时长',dataIndex:'duration_seconds',render:v=>`${Math.ceil(v/60)} 分钟`},{title:'直线距离',dataIndex:'distance_m',render:v=>`${(v/1000).toFixed(2)} km`},{title:'',render:(_,r)=><Button onClick={()=>void openStation(r.station_id,r.pile_id)}>查看方案</Button>}]}/><p className="muted">费率、坐标与可用状态均为模拟；仅比较估算，提交预约时重新校验库存。</p></div>}
      <Table<Station> loading={loading} rowKey="id" dataSource={stations} scroll={{x:750}} pagination={{current:stationPage,pageSize:20,total:stationTotal,showSizeChanger:false,onChange:setStationPage}} columns={[
        {title:'站点 / 来源',dataIndex:'display_name',render:(_,s)=><div className="station-name"><strong>{s.display_name}</strong><small>{s.simulated?'独立业务模拟器':`${s.construction_site} · 网格 ${s.geocoding}`}</small>{s.counts_inconsistent&&<Tag color="orange">原始桩枪计数不一致</Tag>}</div>},
        {title:'装机功率',dataIndex:'station_total_power_kw',render:v=>`${Number(v).toLocaleString()} kW`},
        {title:'充电枪',render:(_,s)=><span>{s.charging_gun_num} <small>（直流{s.dc_charging_gun_num} / 交流{s.ac_charging_gun_num}）</small></span>},
        {title:'距离',render:(_,s)=>s.distance_m!==undefined?`${(s.distance_m/1000).toFixed(2)} km`:'未知'},
        {title:'',render:(_,s)=><Button onClick={()=>void openStation(s.id)}>查看详情</Button>},
      ]}/></section>
    </>}

    {section==='history'&&(!user?<div className="panel"><Empty description="登录模拟账户后浏览匿名公开交易"/><Button onClick={()=>setLoginOpen(true)}>登录查看</Button></div>:<section className="panel"><Segmented style={{marginBottom:20}} value={historyMode} onChange={v=>{setHistoryMode(String(v));setHistoryPage(1);setHistoryStation(null);}} options={[{label:'全部公开历史',value:'public'},{label:'模拟分配样例',value:'assigned'}]}/><Alert type="info" showIcon title={historyMode==='assigned'?'这些记录由系统模拟分配，不代表你的真实历史':'公开历史交易，与登录用户没有真实关联'} description="金额来自原始电费、服务费和总费用字段。数据没有分时计量，不能据此还原精确分时电价。"/>
      {historyStation&&<Tag closable onClose={()=>{setHistoryStation(null);setHistoryPage(1);}}>站点筛选：{historyStation}</Tag>}
      <Table<HistoryRow> loading={loading} rowKey="id" dataSource={history} scroll={{x:900}} pagination={{current:historyPage,pageSize:20,total:historyTotal,showSizeChanger:false,onChange:setHistoryPage}} columns={[
        {title:'匿名站点',dataIndex:'station_id',render:v=><Button type="link" onClick={()=>{setHistoryStation(v);setHistoryPage(1);}}>{v.replace('public-','')}</Button>},
        {title:'开始时间（北京时间）',dataIndex:'charge_start_time',render:localTime},
        {title:'电量',dataIndex:'total_elec_kwh',render:v=>`${Number(v).toFixed(2)} kWh`},
        {title:'电费',dataIndex:'total_elec_fee',render:currency},{title:'服务费',dataIndex:'total_service_fee',render:currency},{title:'合计',dataIndex:'total_fee',render:currency},
        {title:'',render:(_,r)=><Button onClick={()=>void api<typeof historicalBill>('/history/'+r.id).then(setHistoricalBill).catch(e=>toast.error(explain(e)))}>费用分析</Button>},
      ]}/></section>)}

    {section==='billing'&&(!user?<div className="panel"><Empty description="登录后管理自己的模拟业务"/><Button onClick={()=>setLoginOpen(true)}>登录账户</Button></div>:<>
      <Alert type="warning" showIcon title="模拟信用账户，不接入真实资金或征信" description="可用额度＝总额度－冻结－未还款。所有金额与状态由后端事务计算。"/>
      <div className="credit-grid">{[['模拟信用额度',credit?.limit_amount],['可用额度',credit?.available_amount],['预约冻结',credit?.held_amount],['待模拟还款',credit?.outstanding_amount]].map(([label,v])=><div className="panel" key={label}><WalletOutlined/><Statistic title={label} value={v?currency(v):'—'}/></div>)}</div>
      <section className="panel"><Tabs items={[
        {key:'bills',label:'模拟账单',children:<Table<Bill> rowKey="id" dataSource={bills} scroll={{x:750}} pagination={false} columns={[
          {title:'账单编号',dataIndex:'id',render:v=><code>{v.startsWith('sim-anomaly')?'模拟异常样例':v.slice(0,12)}</code>},
          {title:'电费',dataIndex:'energy_fee',render:currency},{title:'服务费',dataIndex:'service_fee',render:currency},{title:'合计',dataIndex:'total_fee',render:currency},
          {title:'状态',dataIndex:'status',render:v=><Tag color={v==='review_required'?'orange':v==='paid'?'green':'default'}>{stateName[v]||v}</Tag>},
          {title:'操作',render:(_,b)=><Space wrap><Button size="small" onClick={()=>void showBill(b.id)}>明细</Button>{b.status==='unpaid'&&<Popconfirm title={`确认模拟支付 ${currency(b.total_fee)}？`} description="仅更新模拟账本，无真实资金流转" onConfirm={()=>action(`/bills/${b.id}/payments`)}><Button size="small" loading={operationBusy}>模拟还款</Button></Popconfirm>}<Button size="small" onClick={()=>{setServiceDialog({bill:b,mode:'ticket'});setReason('');}}>售后</Button>{b.status==='paid'&&<Button size="small" onClick={()=>{setServiceDialog({bill:b,mode:'refund'});setReason('');}}>申请退款</Button>}</Space>},
        ]}/>},
        {key:'reservations',label:'我的模拟预约',children:<Table<Reservation> rowKey="id" dataSource={reservations} pagination={false} scroll={{x:800}} columns={[
          {title:'虚拟充电桩',dataIndex:'pile_id'},{title:'预约开始',dataIndex:'starts_at',render:localTime},{title:'预计金额',dataIndex:'estimated_total',render:currency},
          {title:'状态',dataIndex:'status',render:v=><Tag>{stateName[v]||v}</Tag>},{title:'操作',render:(_,r)=>r.status==='reserved'?<Space><Popconfirm title="确认取消模拟预约？" description="释放相应模拟信用冻结" onConfirm={()=>action(`/reservations/${r.id}/cancel`)}><Button size="small">取消</Button></Popconfirm><Popconfirm title="确认用虚拟时钟模拟完成？" description="按预约费率快照生成模拟会话与账单" onConfirm={()=>action(`/reservations/${r.id}/complete`)}><Button size="small" type="primary">模拟完成</Button></Popconfirm></Space>:null},
        ]}/>},
        {key:'ledger',label:'信用流水',children:<Table rowKey="id" dataSource={ledger} pagination={false} columns={[{title:'动作',dataIndex:'action',render:v=>({hold:'预约冻结',release:'取消释放',settle:'模拟结算',repay:'模拟还款'}[v as string]||v)},{title:'金额',dataIndex:'amount',render:currency},{title:'时间',dataIndex:'created_at',render:localTime}]}/>},
        {key:'service',label:'工单与退款',children:<Table<ServiceItem> rowKey="id" dataSource={services} pagination={false} columns={[{title:'编号',dataIndex:'id',render:v=>v.slice(0,12)},{title:'类型',render:(_,r)=>r.category?'售后工单':'退款申请'},{title:'状态',dataIndex:'status',render:v=>stateName[v]||v},{title:'原因 / 分类',render:(_,r)=>r.reason||r.category}]}/>},
      ]}/></section>
    </>)}

    <Modal open={loginOpen} title={register?'注册模拟账户':'登录 ChargePilot'} onCancel={()=>setLoginOpen(false)} footer={null} destroyOnHidden>
      <Alert type="info" title="演示账户仅用于本地模拟业务" showIcon/>
      <Form form={authForm} layout="vertical" onFinish={values=>void authenticate(values)} initialValues={{username:'demo'}}><Form.Item name="username" label="用户名" rules={[{required:true,pattern:/^[a-zA-Z0-9_]{3,32}$/}]}><Input autoComplete="username"/></Form.Item><Form.Item name="password" label="密码" rules={[{required:true,min:8,max:128}]}><Input.Password autoComplete={register?'new-password':'current-password'}/></Form.Item><Space wrap><Button type="primary" htmlType="submit" loading={authBusy}>{register?'创建模拟账户':'登录'}</Button><Button onClick={()=>{authForm.setFieldsValue({username:'demo',password:'ChargePilot-Demo-2026!'});setRegister(false);}}>填入演示账号</Button><Button type="link" onClick={()=>setRegister(!register)}>{register?'返回登录':'注册账户'}</Button></Space></Form>
    </Modal>

    <Drawer open={Boolean(detail)} title={detail?.station.display_name} onClose={()=>setDetail(null)} size="large">
      {detail&&<><Tag color={detail.station.simulated?'orange':'green'}>{detail.station.simulated?'独立模拟站点':'真实公开历史基础设施'}</Tag><Descriptions bordered column={1} size="small" items={[
        {key:'source',label:'来源',children:detail.station.source},{key:'grid',label:'地理信息',children:detail.station.geocoding?`匿名网格 ${detail.station.geocoding}`:'模拟WGS84坐标'},
        {key:'power',label:'总装机功率',children:`${detail.station.station_total_power_kw} kW`},{key:'type',label:'建设场景',children:detail.station.construction_site},
      ]}/><h3>充电桩 / 历史观测</h3><Table<Pile> size="small" rowKey="id" dataSource={detail.piles} pagination={{pageSize:5}} scroll={{x:460}} columns={[{title:'桩编号',dataIndex:'id',render:v=>v.split(':').at(-1)},{title:'观测额定功率',dataIndex:'observed_max_power_kw',render:v=>v?`${v} kW`:'未知'},{title:'设备',dataIndex:'equipment_classification',render:v=>v||'未知'},{title:'状态',dataIndex:'status',render:v=>v==='unknown'?'无实时数据':v==='available'?'模拟可用':'模拟离线'}]}/>
      {!detail.station.simulated?<Alert type="info" title="此站点没有公开实时状态或现行费率" description="可到历史交易页分析原始费用；预约与费用估算在独立模拟资源上演示。"/>:<div className="estimate-form"><h3>模拟费用与预约</h3><Form layout="vertical"><Form.Item label="虚拟充电桩"><Select value={selectedPile||undefined} onChange={setSelectedPile} options={detail.piles.filter(p=>p.simulated&&p.status==='available').map(p=>({label:`${p.equipment_classification} · ${p.observed_max_power_kw} kW`,value:p.id}))} placeholder="没有可用虚拟资源"/></Form.Item><div className="estimate-inputs"><Form.Item label="电网电量（kWh）"><InputNumber min={.1} max={200} value={energy} onChange={v=>setEnergy(Number(v)||20)}/></Form.Item><Form.Item label="开始时间（本地时区）"><input className="date-input" aria-label="开始时间" type="datetime-local" value={startsAt} onChange={e=>setStartsAt(e.target.value)}/></Form.Item></div><Button loading={operationBusy} disabled={!selectedPile} onClick={()=>void calculate()}>计算模拟费用</Button></Form>
        {estimate&&<div className="estimate-result"><div><span>预计总费用</span><strong>{currency(estimate.total_fee)}</strong></div><p>电费 {currency(estimate.energy_fee)} + 服务费 {currency(estimate.service_fee)} · 约 {Math.ceil(estimate.duration_seconds/60)} 分钟</p><small>{estimate.assumption}</small><Table rowKey="starts_at" size="small" pagination={false} dataSource={estimate.intervals} columns={[{title:'区间开始',dataIndex:'starts_at',render:localTime},{title:'单价',dataIndex:'price_per_kwh',render:v=>`${v} 元/kWh`},{title:'区间电费',dataIndex:'energy_fee',render:currency}]}/><p><Switch checked={useCredit} onChange={setUseCredit}/> 使用模拟信用先充后付</p><Popconfirm title={`确认模拟预约${useCredit?'并冻结额度':''}？`} description={`预计 ${currency(estimate.total_fee)}；这是独立模拟业务`} onConfirm={reserve}><Button type="primary" loading={operationBusy}>确认模拟预约</Button></Popconfirm></div>}
      </div>}</>}
    </Drawer>

    <Modal open={Boolean(historicalBill)} title="公开历史费用分析" onCancel={()=>setHistoricalBill(null)} footer={null} width={650}>
      {historicalBill&&<><Alert showIcon type="info" title={historicalBill.analysis.conclusion}/><Descriptions column={1} bordered items={[
        {key:'station',label:'匿名站点',children:historicalBill.transaction.station_id},{key:'energy',label:'历史充电电量',children:`${historicalBill.transaction.total_elec_kwh} kWh`},
        {key:'energy_fee',label:'原始电费',children:currency(historicalBill.transaction.total_elec_fee)},{key:'service_fee',label:'原始服务费',children:currency(historicalBill.transaction.total_service_fee)},
        {key:'total',label:'原始总费用',children:currency(historicalBill.transaction.total_fee)},{key:'price',label:'平均电费单价（派生）',children:`${historicalBill.analysis.average_electricity_price} 元/kWh`},
        {key:'flags',label:'质量标记',children:historicalBill.analysis.quality_flags.join(' / ')||'未触发规则'},
      ]}/></>}
    </Modal>
    <Modal open={Boolean(billDetail)} title="我的模拟账单明细" onCancel={()=>setBillDetail(null)} footer={null} width={650}>
      {billDetail&&<><Alert type={billDetail.analysis.fee_components_match?'success':'warning'} showIcon title={billDetail.analysis.fee_components_match?'分项金额与总金额一致':'发现分项与总金额不一致，请发起售后核查'}/><Descriptions column={1} bordered items={[
        {key:'e',label:'模拟电费',children:currency(billDetail.order.energy_fee)},{key:'s',label:'模拟服务费',children:currency(billDetail.order.service_fee)},{key:'t',label:'总金额',children:currency(billDetail.order.total_fee)},
      ]}/><h4>模拟计量区间</h4>{billDetail.session.meter_intervals.every(i=>i.starts_at)?<Table rowKey="starts_at" size="small" pagination={false} dataSource={billDetail.session.meter_intervals} columns={[{title:'区间开始',dataIndex:'starts_at',render:localTime},{title:'电量（kWh）',dataIndex:'energy_kwh',render:v=>Number(v).toFixed(3)},{title:'电费',dataIndex:'energy_fee',render:currency}]}/>:<Alert type="warning" title="此模拟异常样例缺少可核对的完整计量明细，请通过售后流程核查。"/>}</>}
    </Modal>
    <Modal open={Boolean(serviceDialog)} title={serviceDialog?.mode==='ticket'?'创建模拟售后工单':'申请模拟退款'} onCancel={()=>setServiceDialog(null)} confirmLoading={operationBusy} onOk={async()=>{if(!serviceDialog||reason.trim().length<3){void toast.info('请填写至少3个字的说明');return;}const suffix=serviceDialog.mode==='ticket'?'tickets':'refunds';const ok=await action(`/bills/${serviceDialog.bill.id}/${suffix}`,serviceDialog.mode==='ticket'?{confirmed:true,category,description:reason}:{confirmed:true,reason});if(ok)setServiceDialog(null);}}>
      <Alert type="info" showIcon title={serviceDialog?.mode==='refund'?'退款申请进入待处理状态，不发生真实资金流转':'工单保存至当前模拟用户的业务记录'}/>{serviceDialog?.mode==='ticket'&&<Select value={category} onChange={setCategory} options={[{label:'账单疑问',value:'billing'},{label:'设备异常',value:'equipment'},{label:'退款售后',value:'refund'},{label:'其他',value:'other'}]}/>}<Input.TextArea aria-label="售后说明" value={reason} onChange={e=>setReason(e.target.value)} maxLength={1000} rows={4} placeholder="请描述需要核查的问题" style={{marginTop:15}}/>
    </Modal>
  </div>;
}
