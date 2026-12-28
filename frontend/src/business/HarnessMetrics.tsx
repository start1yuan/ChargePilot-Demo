import { Collapse } from 'antd';

export type HarnessUsage = {
  calls?: number; total_tokens?: number; input_tokens?: number; output_tokens?: number;
  estimated_cost_usd?: string; usage_complete?: boolean;
  cache_hit_tokens?: number | null; cache_miss_tokens?: number | null;
  provider_cache_hit_rate?: number | null; answer_origin?: string;
  performance?: {
    queue_ms?: number; active_ms?: number; first_visible_event_ms?: number;
    first_model_token_ms?: number; execution_path?: string;
    counters?: Record<string, number>;
    spans?: Record<string, { count: number; total_ms: number }>;
    model_requests?: {message_bytes_by_role?: Record<string, number>; tool_schema_bytes?: number}[];
  };
};
const ms = (v?: number) => v === undefined ? '不可用' : `${v.toFixed(1)} ms`;
const count = (v?: number | null) => v == null ? '不可用' : v.toLocaleString();
const origins: Record<string,string> = {
  deterministic_tool: '后端工具结果', source_extractive: '已核验原文',
  deterministic_business_result: '后端业务结果', model_or_verified_source: '模型草稿经后端核验',
};
const roles: Record<string,string> = {system:'系统与任务状态', user:'用户消息', assistant:'助手消息', tool:'工具结果', schemas:'工具定义'};

export default function HarnessMetrics({usage, activeSeconds, scripted}: {usage: HarnessUsage; activeSeconds?: number; scripted: boolean}) {
  const perf = usage.performance;
  const counters = perf?.counters ?? {};
  const latest = perf?.model_requests?.at(-1);
  const parts = latest ? Object.entries({...latest.message_bytes_by_role, schemas: latest.tool_schema_bytes ?? 0}).filter(([, size]) => size > 0) : [];
  const totalBytes = parts.reduce((sum, [,size]) => sum + size, 0);
  return <div className="agent-usage" aria-label="任务性能与用量">
    <p>{scripted ? '脚本模型调用' : '模型请求'} {count(usage.calls)} 次</p>
    {!scripted && <>
      <p>输入 {count(usage.input_tokens)} · 输出 {count(usage.output_tokens)} Token</p>
      <p>估算 USD {usage.estimated_cost_usd == null ? '不可用' : Number(usage.estimated_cost_usd).toFixed(6)}</p>
    </>}
    {usage.usage_complete === false && <p>部分用量未知，预算保留保守费用上界。</p>}
    {usage.answer_origin && <p>回答依据：{origins[usage.answer_origin] ?? '已保存结果'}</p>}
    <small>{scripted ? '脚本验收无供应商用量与费用。' : '费用按配置费率估算。'}</small>
    {perf && <Collapse size="small" ghost items={[{key:'performance', label:'查看执行性能与缓存', children:<>
      <p>实际执行 {ms(activeSeconds === undefined ? perf.active_ms : activeSeconds * 1000)} · 排队 {ms(perf.queue_ms)}</p>
      <p>首事件 {ms(perf.first_visible_event_ms)} · 首模型文本 {ms(perf.first_model_token_ms)}</p>
      <p>供应商缓存命中 Token {count(usage.cache_hit_tokens)} · 未命中 {count(usage.cache_miss_tokens)}</p>
      <p>供应商 Token 命中率 {usage.provider_cache_hit_rate == null ? '不可用' : `${(usage.provider_cache_hit_rate * 100).toFixed(1)}%`}</p>
      {Object.entries(perf.spans ?? {}).filter(([k]) => k.startsWith('node.') || ['context','rag','db_cursor','model_queue'].includes(k)).map(([key,v]) => <p key={key}>{key}: {ms(v.total_ms)}（{v.count}次）</p>)}
      {Object.entries(counters).filter(([k]) => /cache|tool|retr|embedding|bm25|sql|retrie|repair/.test(k)).map(([key,v]) => <p key={key}>{key}: {v}</p>)}
      {totalBytes > 0 && <div>
        <strong>最后一次模型输入结构（字节占比）</strong>
        {parts.map(([key,size]) => <p key={key}>{roles[key] ?? key} {size.toLocaleString()} B · {(100 * size / totalBytes).toFixed(1)}%</p>)}
        <small>按已记录的消息和工具定义字节计算，供应商只返回请求级 Token。</small>
      </div>}
      <small>首事件为服务端持久事件可用时间；不是浏览器绘制耗时。节点含子调用，不能直接相加。应用缓存与供应商缓存分开统计；旧记录缺失值显示不可用。</small>
    </>}]} />}
  </div>;
}
