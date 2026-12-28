import { useEffect, useState } from 'react';
import { Alert, Button, Card, Empty, Form, Input, Modal, Select, Space, Statistic, Table, Tabs, Tag, message } from 'antd';
import { BookOutlined, DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { api, explain, token } from './api';
import './knowledge.css';

type Memory = {id:string;key:string;value:string|null;version:number;status:string;source_type:string;source_message_id:string|null;expires_at:number|null;updated_at:number};
type Chunk = {id:string;title:string;section:string;version:string;content:string;citation:string;metadata_json:{path?:string};scores?:{bm25?:number;dense?:number;rrf?:number}};
type Report = {id:string;model:string;split:string;configuration:{memory:boolean;rag:boolean;context:string};limits:string;summary:{total:number;evaluated:number;passed:number;pass_rate:number|null;total_calls:number;total_tokens:number;estimated_cost_usd:string;wall_p95_ms:number|null;by_category:Record<string,{evaluated:number;passed:number;pass_rate:number|null}>}};
const keys:Record<string,string> = {connector_type:'快慢充偏好',budget_yuan:'充电预算（元）',usual_time:'常用时间',preferred_station:'常用站点',price_priority:'排序偏好'};
const prettyValue = (row:Memory) => row.key==='connector_type'?({ac:'交流慢充',dc:'直流快充'}[row.value||'']||'—'):row.key==='price_priority'?({cost:'费用优先',speed:'速度优先',distance:'距离优先'}[row.value||'']||'—'):row.value||'—';

export default function Knowledge({onGoBilling}:{onGoBilling:()=>void}) {
  const [toast,holder] = message.useMessage();
  const [modal,modalHolder] = Modal.useModal();
  const [memories,setMemories] = useState<Memory[]>([]);
  const [retention,setRetention] = useState('');
  const [error,setError] = useState('');
  const [editing,setEditing] = useState<Memory|true|null>(null);
  const [saving,setSaving] = useState(false);
  const [form] = Form.useForm<{key:string;value:string}>();
  const selectedKey = Form.useWatch('key',form);
  const [query,setQuery] = useState('取消预约后冻结额度如何处理？');
  const [mode,setMode] = useState('hybrid');
  const [searching,setSearching] = useState(false);
  const [results,setResults] = useState<Chunk[]>([]);
  const [retrieval,setRetrieval] = useState<{answerable:boolean;dense_error?:string|null;reason?:string;reranker?:string}|null>(null);
  const [reports,setReports] = useState<Report[]>([]);
  const [reportId,setReportId] = useState('');
  const [source,setSource] = useState<Chunk|null>(null);
  const loggedIn=Boolean(token());
  async function loadMemories(){try{const r=await api<{items:Memory[];retention:string}>('/memories?include_deleted=true');setMemories(r.items);setRetention(r.retention);}catch(e){setError(explain(e));}}
  async function loadReports(){try{const r=await api<{items:Report[];preferred:string}>('/evaluations');setReports(r.items);setReportId(current=>r.items.some(v=>v.id===current)?current:r.preferred||'');}catch(e){setError(explain(e));}}
  useEffect(()=>{if(loggedIn){void loadMemories();void loadReports();}},[]);
  async function save(){try{const values=await form.validateFields();setSaving(true);const existing=memories.find(v=>v.key===values.key);await api('/memories',{method:'POST',body:JSON.stringify({...values,expected_version:existing?.version||0,confirmed:true})});setEditing(null);await loadMemories();void toast.success('偏好已保存，后续对话将使用新版本');}catch(e){setError(explain(e));}finally{setSaving(false);}}
  function remove(row:Memory){modal.confirm({title:'删除这项长期偏好？',content:'后续召回将失效；原始聊天与业务审计独立保留。',okText:'删除这项偏好',cancelText:'返回',okButtonProps:{danger:true},onOk:async()=>{try{await api('/memories/'+row.id,{method:'DELETE',body:JSON.stringify({confirmed:true,expected_version:row.version})});await loadMemories();}catch(e){setError(explain(e));throw e;}}});}
  async function search(){setSearching(true);setError('');try{const r=await api<{items:Chunk[];answerable:boolean;dense_error?:string|null;reason?:string;reranker?:string}>('/knowledge/search',{method:'POST',body:JSON.stringify({query,mode,top_k:5})});setResults(r.items);setRetrieval(r);}catch(e){setError(explain(e));}finally{setSearching(false);}}
  const report=reports.find(v=>v.id===reportId);
  if(!loggedIn)return <section className="panel"><Empty description="登录模拟账户后管理自己的偏好、查看知识证据与测评"/><Button type="primary" onClick={onGoBilling}>到账单页登录</Button></section>;
  return <div>{holder}{modalHolder}<div className="product-heading"><div><span className="eyebrow">CHARGEPILOT / MEMORY & KNOWLEDGE</span><h1>偏好有来源，回答有证据</h1><p>管理自己的充电记忆，检索模拟业务手册，查看实际运行的测评结果。</p></div></div>
    {error&&<Alert type="warning" showIcon title={error} closable onClose={()=>setError('')}/>}
    <Tabs items={[
      {key:'memory',label:'长期偏好',children:<><Alert showIcon type="info" title="只保存明确授权的充电偏好" description={retention||'明确说“记住我喜欢慢充”等指令时保存；普通提问不自动成为长期记忆。'}/><div className="knowledge-toolbar"><Space><Button type="primary" icon={<PlusOutlined/>} onClick={()=>{form.setFieldsValue({key:'connector_type',value:'ac'});setEditing(true);}}>新增偏好</Button><Button icon={<ReloadOutlined/>} onClick={()=>void loadMemories()}>刷新偏好</Button></Space><Tag>来源与版本可追溯</Tag></div><section className="panel"><Table<Memory> rowKey="id" dataSource={memories} pagination={false} columns={[
        {title:'偏好',render:(_,r)=>keys[r.key]||r.key},{title:'保存的值',render:(_,r)=>prettyValue(r)},
        {title:'状态',render:(_,r)=><Tag color={r.status==='active'?'green':'default'}>{r.status==='deleted'?'已删除':r.expires_at&&r.expires_at*1000<Date.now()?'已过期':'有效'}</Tag>},
        {title:'版本 / 来源',render:(_,r)=><span>v{r.version} · {r.source_type==='explicit_user_message'?'明确消息':'用户确认'}<small className="memory-date">{new Date(r.updated_at*1000).toLocaleString('zh-CN')}</small></span>},
        {title:'操作',render:(_,r)=><Space><Button size="small" icon={<EditOutlined/>} onClick={()=>{form.setFieldsValue({key:r.key,value:r.value||''});setEditing(r);}}>{r.status==='deleted'?'重新保存':'修改'}</Button>{r.status!=='deleted'&&<Button danger size="small" icon={<DeleteOutlined/>} onClick={()=>remove(r)}>删除</Button>}</Space>},
      ]}/></section></>},
      {key:'knowledge',label:'知识检索',children:<><Alert showIcon type="info" title="24 篇模拟业务手册" description="结构化账户与实时模拟订单通过业务工具查询。这里的文档不是政府政策、真实金融合同或运营商承诺。"/><div className="knowledge-toolbar"><Input aria-label="知识问题" value={query} onChange={e=>setQuery(e.target.value)} onPressEnter={()=>void search()} style={{maxWidth:560}}/><Space><Select aria-label="检索方式" value={mode} onChange={setMode} options={[{value:'hybrid',label:'混合检索'},{value:'bm25',label:'关键词检索'},{value:'dense',label:'语义检索'}]}/><Button type="primary" icon={<SearchOutlined/>} loading={searching} onClick={()=>void search()}>检索知识</Button></Space></div>{retrieval&&!retrieval.answerable&&<Alert type="warning" showIcon title="当前知识库没有可支持答案的证据" description="请补充问题范围；助手不应据此编造政策或业务规则。"/>}{retrieval?.dense_error&&<Alert type="warning" title="语义检索暂不可用" description="当前只展示可用的关键词证据，服务详情已写入运行记录。"/>}<div className="knowledge-results">{results.map(c=><Card key={c.id} title={<span><BookOutlined/> {c.title}</span>} extra={<Tag>{c.citation}</Tag>}><small>{c.section} · {c.version} · 模拟规则</small><p>{c.content.slice(0,220)}{c.content.length>220?'…':''}</p><Button onClick={()=>setSource(c)}>查看原文证据</Button></Card>)}</div></>},
      {key:'eval',label:'测评结果',children:<><div className="knowledge-toolbar"><Select aria-label="测评批次" value={reportId||undefined} onChange={setReportId} style={{minWidth:300}} options={reports.map(r=>({value:r.id,label:`${r.id} · ${r.model}`}))}/><Button icon={<ReloadOutlined/>} onClick={()=>void loadReports()}>刷新报告</Button></div>{report?<><Alert type="info" showIcon title="实际模型调用与程序化判分" description={`当前批次：${report.split}；Memory ${report.configuration?.memory?'开启':'关闭'}，RAG ${report.configuration?.rag?'开启':'关闭'}，上下文 ${report.configuration?.context||'未记录'}。${report.limits}`}/><div className="eval-stats"><Card><Statistic title="已评测 / 题目数" value={report.summary.evaluated} suffix={'/ '+report.summary.total}/></Card><Card><Statistic title="严格通过率" value={(report.summary.pass_rate||0)*100} precision={1} suffix="%"/></Card><Card><Statistic title="模型请求数" value={report.summary.total_calls}/></Card><Card><Statistic title="估算费用（USD，非账单）" value={Number(report.summary.estimated_cost_usd)} precision={4}/></Card></div><section className="panel"><Table pagination={false} rowKey="category" dataSource={Object.entries(report.summary.by_category).map(([category,v])=>({category,...v}))} columns={[{title:'题目类别',dataIndex:'category'},{title:'已评测',dataIndex:'evaluated'},{title:'通过',dataIndex:'passed'},{title:'通过率',render:(_,r)=>r.pass_rate===null?'—':(r.pass_rate*100).toFixed(1)+'%'}]}/><p className="muted">累计 {report.summary.total_tokens.toLocaleString()} Token；任务耗时 P95 {((report.summary.wall_p95_ms||0)/1000).toFixed(2)} 秒。包含工具、自动确认与恢复；不包含真实人工审批等待。</p></section></>:<Empty description="尚无测评报告，运行脚本后显示实际结果"/>}</>},
    ]}/>
    <Modal open={editing!==null} title="保存我的充电偏好" onCancel={()=>setEditing(null)} onOk={()=>void save()} okText="保存偏好" cancelText="返回" confirmLoading={saving}><Form form={form} layout="vertical"><Form.Item name="key" label="偏好类型" rules={[{required:true}]}><Select disabled={editing!==true} options={Object.entries(keys).map(([value,label])=>({value,label}))}/></Form.Item><Form.Item name="value" label="保存的值" rules={[{required:true}]}>{selectedKey==='connector_type'?<Select options={[{value:'ac',label:'交流慢充'},{value:'dc',label:'直流快充'}]}/>:selectedKey==='price_priority'?<Select options={[{value:'cost',label:'费用优先'},{value:'speed',label:'速度优先'},{value:'distance',label:'距离优先'}]}/>:<Input placeholder={selectedKey==='budget_yuan'?'例如 30':selectedKey==='usual_time'?'例如 22:30':'例如 sim-station-03'}/>}</Form.Item></Form><p className="muted">偏好不构成预约、支付或其他业务审批。修改会使旧摘要与旧记忆上下文失效。</p></Modal>
    <Modal open={source!==null} title={source?.title} footer={null} onCancel={()=>setSource(null)} width={720}><Tag>{source?.citation}</Tag><p>{source?.section} · {source?.version} · 模拟规则</p><pre className="knowledge-source">{source?.content}</pre><small>{source?.metadata_json?.path}</small></Modal>
  </div>;
}
