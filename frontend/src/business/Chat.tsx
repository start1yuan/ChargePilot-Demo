import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Collapse, Empty, Input, Select, Space, Tag, Timeline, message, Modal } from 'antd';
import { ApiOutlined, PlusOutlined, SendOutlined, StopOutlined, SyncOutlined } from '@ant-design/icons';
import { api, explain, token } from './api';
import HarnessMetrics, { type HarnessUsage } from './HarnessMetrics';
import './chat.css';

type Session = {id:string;title:string};
type Message = {id:string;role:string;content:string};
type Run = {id:string;session_id:string;status:string;answer:string|null;usage:HarnessUsage;active_seconds?:number;error_code:string|null};
type Approval = {id:string;tool:string;status:string;args_hash:string;expires_at:number;snapshot:Record<string,unknown>;arguments:Record<string,unknown>};
type Receipt = {operation_id:string;action:string;business_status:string;result:Record<string,{id?:string}>|null};
type Outcome = {workflow_status:string;answer_status:string;answer_generation_status:string;committed_operations:number;receipts:Receipt[]};
const actionNames:Record<string,string> = {reserve_charger:'模拟预约',cancel_reservation:'取消模拟预约',create_simulated_payment:'模拟支付',create_support_ticket:'模拟售后工单'};
type ContextInfo = {citations?:string[];memory_keys?:string[];history_before_estimate?:number;history_after_estimate?:number;summary_status?:string;evidence_assessment?:{status?:string;missing_facets?:string[]};constraint_policy?:{status?:string}};
type Evidence = {id:string;title:string;section:string;version:string;content:string};
type Event = {run_id:string;seq:number;type:string;payload:{text?:string;intent?:string;steps?:string[];name?:string;result?:unknown;status?:string;answer?:string;error_code?:string;usage?:Run['usage']}};
const terminal = (s:string) => ['succeeded','failed','cancelled'].includes(s);
const eventNames:Record<string,string> = {run_started:'任务开始',route_selected:'任务计划',tool_started:'工具调用中',tool_finished:'工具返回',run_finished:'任务完成',run_failed:'任务失败',run_cancelled:'任务取消',run_waiting_approval:'等待单次审批',run_paused:'任务暂停',run_recovering:'从检查点恢复',approval_decided:'已记录审批决定',context_built:'上下文与证据已组装'};

export default function Chat({onGoBilling}:{onGoBilling:()=>void}) {
  const [toast,context] = message.useMessage();
  const [user,setUser] = useState<{id:string;username:string}|null>(null);
  const [model,setModel] = useState('');
  const [sessions,setSessions] = useState<Session[]>([]);
  const [sessionId,setSessionId] = useState('');
  const [messages,setMessages] = useState<Message[]>([]);
  const [prompt,setPrompt] = useState('');
  const [answer,setAnswer] = useState('');
  const [run,setRun] = useState<Run|null>(null);
  const [events,setEvents] = useState<Event[]>([]);
  const [contextInfo,setContextInfo] = useState<ContextInfo>({});
  const [evidence,setEvidence] = useState<Evidence|null>(null);
  const [outcomeInfo,setOutcomeInfo] = useState<Outcome|null>(null);
  const [executions,setExecutions] = useState<Receipt[]>([]);
  const [approvals,setApprovals] = useState<Approval[]>([]);
  const [deciding,setDeciding] = useState(false);
  const activeSession = useRef('');
  const activeRun = useRef('');
  const [connected,setConnected] = useState(false);
  const [submitting,setSubmitting] = useState(false);
  const [error,setError] = useState('');
  const abort = useRef<AbortController|null>(null);
  const cursor = useRef(0);
  const busy = submitting || Boolean(run&&!terminal(run.status));
  useEffect(()=>{void api<{model:string}>('/meta').then(v=>setModel(v.model)).catch(()=>setModel(''));},[]);
  useEffect(()=>{if(token())api<{id:string;username:string}>('/me').then(setUser).catch(()=>setUser(null));return()=>abort.current?.abort();},[]);
  useEffect(()=>{if(user)void api<{items:Session[]}>('/conversations').then(r=>{setSessions(r.items);if(r.items.length)setSessionId(current=>current||r.items[0].id);}).catch(e=>setError(explain(e)));},[user]);
  useEffect(()=>{if(!sessionId)return;activeSession.current=sessionId;activeRun.current='';abort.current?.abort();setEvents([]);setApprovals([]);setExecutions([]);setOutcomeInfo(null);setContextInfo({});setRun(null);setAnswer('');cursor.current=0;
    Promise.all([api<{items:Message[]}>(`/conversations/${sessionId}/messages`),api<{items:Run[]}>(`/conversations/${sessionId}/runs`)]).then(([history,runs])=>{if(activeSession.current!==sessionId||activeRun.current)return;setMessages(history.items);if(runs.items.length){activeRun.current=runs.items[0].id;setRun(runs.items[0]);void stream(runs.items[0].id);}}).catch(e=>setError(explain(e)));},[sessionId]);
  async function newSession() {try {const s=await api<Session>('/conversations',{method:'POST',body:JSON.stringify({title:'新的充电规划'})});setSessions(v=>[s,...v]);setSessionId(s.id);return s.id;}catch(e){setError(explain(e));return '';}}
  async function stream(runId:string) {
    abort.current?.abort();
    const control=new AbortController();abort.current=control;
    setConnected(true);setError('');
    try {
      await refreshOutcome(runId);
      const response=await fetch(`/api/runs/${runId}/events?after=${cursor.current}`,{headers:{Authorization:`Bearer ${token()}`},signal:control.signal});
      if(!response.ok||!response.body)throw new Error('SSE unavailable');
      const reader=response.body.getReader();const decoder=new TextDecoder();let buffer='';
      while(true){const {done,value}=await reader.read();if(done)break;buffer+=decoder.decode(value,{stream:true});buffer=buffer.replace(/\r\n/g,'\n');let at;
        while((at=buffer.indexOf('\n\n'))>=0){const frame=buffer.slice(0,at);buffer=buffer.slice(at+2);const data=frame.split('\n').filter(l=>l.startsWith('data: ')).map(l=>l.slice(6)).join('\n');if(!data)continue;
          const event=JSON.parse(data) as Event;if(control.signal.aborted||activeRun.current!==runId||event.run_id!==runId||event.seq<=cursor.current)continue;cursor.current=event.seq;
          if(event.type==='answer_delta'){setAnswer(v=>v+(event.payload.text||''));}else{setEvents(v=>[...v,event]);}
          if(event.type==='run_finished'||event.type==='run_failed'||event.type==='run_cancelled'||event.type==='run_waiting_approval'||event.type==='run_paused'){
            await refreshRun(runId,control.signal);
          }
        }
      }
      await refreshRun(runId,control.signal);
    } catch(e){if(!control.signal.aborted)setError(explain(e));}
    finally{if(abort.current===control)setConnected(false);}
  }
  async function refreshOutcome(runId:string) {
    try {const value=await api<Outcome>(`/runs/${runId}/outcome`);if(activeRun.current!==runId)return;setOutcomeInfo(value);setExecutions(value.receipts.filter(v=>v.business_status==='committed'));}
    catch(e){setError(explain(e));}
  }
  async function refreshRun(runId:string,signal:AbortSignal) {
    const sid=activeSession.current;
    const [final,history,proposals,outcome,context]=await Promise.all([
      api<Run>('/runs/'+runId), api<{items:Message[]}>(`/conversations/${sid}/messages`),
      api<{items:Approval[]}>(`/runs/${runId}/approvals`), api<Outcome>(`/runs/${runId}/outcome`), api<{manifest:ContextInfo|null}>(`/runs/${runId}/context`),
    ]);
    if(signal.aborted||activeRun.current!==runId||activeSession.current!==sid)return;
    setOutcomeInfo(outcome);setRun(final);setMessages(history.items);setApprovals(proposals.items);setAnswer('');setContextInfo(context.manifest||{});
    setExecutions(outcome.receipts.filter(v=>v.business_status==='committed'));
    if(final.error_code)setError(final.error_code);
  }
  async function source(citation:string) {const id=citation.match(/\[(KB\d{2}:\d+)@/)?.[1];if(!id)return;try{setEvidence(await api<Evidence>('/knowledge/chunks/'+encodeURIComponent(id)));}catch(e){setError(explain(e));}}
  async function send() {
    if(!prompt.trim()||!user)return;setSubmitting(true);setError('');
    const goal=prompt.trim();let sid=sessionId;
    try {
      if(!sid)sid=await newSession();if(!sid)return;
      const pendingKey='chargepilot_pending_'+sid;
      const previous=sessionStorage.getItem(pendingKey);const pending=previous?JSON.parse(previous):null;
      const body={session_id:sid,message:goal,request_id:pending?.message===goal?pending.request_id:crypto.randomUUID()};
      sessionStorage.setItem(pendingKey,JSON.stringify(body));
      const next=await api<Run>('/runs',{method:'POST',body:JSON.stringify(body)});
      sessionStorage.removeItem(pendingKey);activeRun.current=next.id;setApprovals([]);setExecutions([]);setOutcomeInfo(null);setRun(next);setEvents([]);setAnswer('');cursor.current=0;setPrompt('');
      const history=await api<{items:Message[]}>(`/conversations/${sid}/messages`);setMessages(history.items);
      void stream(next.id);
    }catch(e){setError(explain(e));}finally{setSubmitting(false);}
  }
  async function cancel() {if(run){try{await api('/runs/'+run.id+'/cancel',{method:'POST'});void toast.info('已申请取消，将在下一安全检查点终止');}catch(e){setError(explain(e));}}}
  async function decide(item:Approval,decision:'approve'|'reject') {setDeciding(true);try{await api(`/approvals/${item.id}/decision`,{method:'POST',body:JSON.stringify({decision,args_hash:item.args_hash})});if(run)void stream(run.id);}catch(e){setError(explain(e));}finally{setDeciding(false);}}
  async function control(action:'pause'|'resume') {if(!run)return;try{setRun(await api<Run>(`/runs/${run.id}/${action}`,{method:'POST'}));void stream(run.id);}catch(e){setError(explain(e));}}
  if(!user)return <section className="panel"><Empty description="登录模拟账户后启用真实在线充电助手"/><Button type="primary" onClick={onGoBilling}>到账单页登录</Button><p className="muted">助手提供模拟业务操作提案，每次写操作都需要单独确认。</p></section>;
  return <div className="agent-workspace">{context}<div className="product-heading"><div><span className="eyebrow">CHARGEPILOT / AGENT WORKSPACE</span><h1>把充电问题，交给可审计的助手</h1><p>{model.startsWith('offline_')?'脚本模型验收（不代表真实模型效果）':model||'模型配置读取中'} · 数据库工具 · 公开任务计划与流式执行事件</p></div><Tag color="green">{user.username} · LangGraph · Memory/RAG</Tag></div>
    <Alert showIcon type="info" title="单次审批 · 可恢复执行" description="查询数据库证据，审批后执行模拟预约、取消、支付或工单。取消任务不会撤销已经完成的操作。已支持明确授权的充电偏好记忆和模拟业务手册检索。"/>
    <div className="agent-toolbar"><Space wrap><Select aria-label="选择会话" value={sessionId||undefined} onChange={setSessionId} options={sessions.map(s=>({label:s.title,value:s.id}))} placeholder="选择或创建会话" style={{minWidth:230}} disabled={busy}/><Button icon={<PlusOutlined/>} onClick={()=>void newSession()} disabled={busy}>新会话</Button></Space><Space>{run&&run.status==='paused'&&<Button onClick={()=>void control('resume')}>继续任务</Button>}{run&&run.status==='running'&&<Button onClick={()=>void control('pause')}>暂停任务</Button>}{run&&<Tag color={run.status==='succeeded'?'green':run.status==='failed'?'red':'default'}>{run.status}</Tag>}{run&&<Button onClick={()=>void refreshOutcome(run.id)}>查询原操作回执</Button>}{run&&!connected&&<Button icon={<SyncOutlined/>} onClick={()=>void stream(run.id)}>重连事件</Button>}</Space></div>
    {outcomeInfo&&<Space><Tag>Agent 流程：{outcomeInfo.workflow_status}</Tag><Tag>最终回答：{outcomeInfo.answer_status}</Tag><Tag>模型成稿：{outcomeInfo.answer_generation_status}</Tag><Tag>业务提交：{outcomeInfo.committed_operations} 项</Tag><Button onClick={onGoBilling}>查看业务当前状态</Button></Space>}
    {error&&<Alert type="warning" showIcon title={error} description="Agent 流程未完成不代表业务未提交。请核对下方业务回执；刷新/重连只查询原任务，不重复发起操作。"/>}
    {executions.length>0&&<Alert type="success" showIcon title={`业务已提交：${executions.length} 项模拟操作（独立于 Agent 回答）`} description={<ul>{executions.map(v=><li key={v.operation_id}>{actionNames[v.action]||v.action}已提交，资源编号：{Object.values(v.result||{}).filter(x=>x&&typeof x==='object'&&x.id).map(x=>x.id).join('、')||v.operation_id}。操作号：{v.operation_id}，来自同事务业务账本。</li>)}</ul>}/>}
    {approvals.filter(a=>a.status==='pending'&&(!run||!terminal(run.status))).map(item=><section className="approval-card" key={item.id}><div><Tag color="orange">待确认 · 仅本次模拟操作</Tag><h3>{{reserve_charger:'预约模拟充电桩',cancel_reservation:'取消模拟预约',create_simulated_payment:'模拟账单支付',create_support_ticket:'创建模拟售后工单'}[item.tool]||item.tool}</h3><p>有效至 {new Date(item.expires_at*1000).toLocaleString('zh-CN')}</p><dl>{Object.entries(item.snapshot).filter(([k])=>!['action','simulated'].includes(k)).map(([k,v])=><div key={k}><dt>{{station_id:'模拟站点',pile_id:'模拟桩',estimated_total:'预计费用（元）',amount:'模拟金额（元）',starts_at:'开始时间',ends_at:'结束时间',tariff_version:'费率版本',use_credit:'使用模拟信用',bill_id:'账单',reservation_id:'预约',status:'当前状态',credit_held:'冻结金额（元）',category:'问题分类',description:'工单描述'}[k]||k}</dt><dd>{typeof v==='boolean'?(v?'是':'否'):String(v)}</dd></div>)}</dl></div><Space><Button danger disabled={deciding||run?.status==='paused'} onClick={()=>void decide(item,'reject')}>拒绝此操作</Button><Button type="primary" loading={deciding} disabled={run?.status==='paused'} onClick={()=>void decide(item,'approve')}>确认本次模拟操作</Button></Space></section>)}
    <div className="agent-grid"><section className="panel chat-panel"><div className="chat-messages">{messages.length===0&&!answer&&<Empty description="从一个具体任务开始"/>}{messages.map(m=><div className={'chat-message '+m.role} key={m.id}><span className="chat-role">{m.role==='user'?'你':'ChargePilot'}</span><div>{m.content}</div></div>)}{answer&&<div className="chat-message assistant"><span className="chat-role">ChargePilot · 正在输出</span><div>{answer}<span className="stream-caret"/></div></div>}</div>
      <div className="chat-compose"><Input.TextArea aria-label="充电任务" placeholder="例如：比较20kWh、预算50元的模拟充电方案，并指定明天10点开始" value={prompt} onChange={e=>setPrompt(e.target.value)} maxLength={4000} autoSize={{minRows:3,maxRows:7}} disabled={busy}/><div><small>公开数据无用户归属或精确坐标；答案以工具证据为准。</small><Space>{busy&&<Button icon={<StopOutlined/>} onClick={()=>void cancel()}>取消任务</Button>}<Button type="primary" icon={<SendOutlined/>} loading={submitting} disabled={busy||!prompt.trim()} onClick={()=>void send()}>发送任务</Button></Space></div></div>
    </section><aside className="panel trace-panel"><h3><ApiOutlined/> 实时执行时间线</h3>{events.length===0?<Empty description="任务开始后显示真实工具事件"/>:<Timeline items={events.map(e=>({key:e.seq,color:e.type==='run_failed'?'red':e.type==='run_finished'?'green':'gray',content:<div><strong>{eventNames[e.type]||e.type}</strong>{e.payload.name&&<code>{e.payload.name}</code>}{e.payload.steps&&<ol>{e.payload.steps.map((step,i)=><li key={i}>{step}</li>)}</ol>}{e.type==='tool_finished'&&<Collapse size="small" ghost items={[{key:'result',label:'查看工具证据',children:<pre>{JSON.stringify(e.payload.result,null,2)}</pre>} ]}/>}</div>}))}/>}
      {contextInfo.evidence_assessment?.status&&<Alert type={contextInfo.evidence_assessment.status==='sufficient'?'success':'warning'} title={{sufficient:'现有资料支持',partial:'仅部分问题有依据',insufficient:'现有资料不足，无法确认'}[contextInfo.evidence_assessment.status]||'证据待检查'} description={contextInfo.evidence_assessment.missing_facets?.join('、')}/>}
      {(contextInfo.citations?.length||0)>0&&<div className="agent-usage"><h4>本次知识证据</h4><Space wrap>{contextInfo.citations?.map(c=><Button size="small" key={c} onClick={()=>void source(c)}>{c}</Button>)}</Space></div>}
      {contextInfo.history_before_estimate!==undefined&&<div className="agent-usage"><p>已注入偏好 {contextInfo.memory_keys?.length||0} 项</p><p>历史字节上界估算 {contextInfo.history_before_estimate} → {contextInfo.history_after_estimate}</p><small>不是模型精确 Token 数；摘要：{contextInfo.summary_status}</small></div>}
      {run?.usage?.calls!==undefined&&<HarnessMetrics usage={run.usage} activeSeconds={run.active_seconds} scripted={model.startsWith('offline_')}/>}
    </aside></div><Modal open={evidence!==null} onCancel={()=>setEvidence(null)} title={evidence?.title} footer={null} width={720}><Tag>{evidence?.id}@{evidence?.version}</Tag><p>{evidence?.section} · 模拟业务手册</p><pre style={{whiteSpace:'pre-wrap',lineHeight:2}}>{evidence?.content}</pre></Modal></div>;
}
