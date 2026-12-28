export class ApiError extends Error {
  constructor(public code: string, public definite: boolean = true) { super(code); }
}
export const token = () => sessionStorage.getItem('chargepilot_token');
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch('/api' + path, {
    ...init, signal: AbortSignal.timeout(15000),
    headers: { 'Content-Type': 'application/json', ...(token() ? { Authorization: `Bearer ${token()}` } : {}), ...init?.headers },
  });
  const body = await response.json();
  if (!response.ok) throw new ApiError(body.detail?.code || `HTTP_${response.status}`, [400,401,403,404,409,422].includes(response.status));
  return body as T;
}
const pendingKeys = new Map<string, string>();
export async function write<T>(path: string, body: object): Promise<T> {
  const identity = path + JSON.stringify(body);
  if (!pendingKeys.has(identity)) pendingKeys.set(identity, crypto.randomUUID());
  try {
    const result = await api<T>(path, { method: 'POST', body: JSON.stringify(body), headers: { 'Idempotency-Key': pendingKeys.get(identity)! } });
    pendingKeys.delete(identity);
    return result;
  } catch (error) {
    if (error instanceof ApiError && error.definite) pendingKeys.delete(identity);
    throw error;
  }
}
const errors: Record<string, string> = {
  MEMORY_VERSION_CONFLICT: '偏好已经更新，请刷新后再保存', INVALID_MEMORY_VALUE: '请检查偏好的取值与格式', MEMORY_KEY_NOT_ALLOWED: '这类信息不在长期偏好保存范围内', MEMORY_CONTEXT_INVALIDATED: '偏好已变更，旧任务已停止，请重新发起任务',
  AUTH_REQUIRED: '请先登录模拟账户', INVALID_TOKEN: '登录已过期，请重新登录', INVALID_CREDENTIALS: '用户名或密码不正确',
  RESERVATION_CONFLICT: '这个时段已被预约，请选择其他时间或充电桩', INSUFFICIENT_SIMULATED_CREDIT: '模拟信用额度不足',
  PILE_UNAVAILABLE: '模拟充电桩当前不可预约', VALIDATION_ERROR: '请检查必填信息、数值和时间',
  INVALID_RESERVATION_STATE: '预约状态已变化，请刷新后查看', INVALID_PAYMENT_STATE: '账单状态已变化，请刷新后查看',
  RESOURCE_NOT_FOUND: '资源不存在或不属于当前用户', DATABASE_CONFLICT: '操作发生冲突，请刷新核对结果',
  REFUND_ALREADY_REQUESTED: '该账单已申请退款', START_TIME_OUT_OF_RANGE: '请选择未来30天内的时间',
  PLAN_CONSTRAINT_VIOLATION: '该方案超过24小时或不满足功率约束，请降低电量或选择快充',
};
export function explain(error: unknown): string {
  if (error instanceof ApiError) return errors[error.code] || error.code;
  return '连接中断或请求超时。写操作重试会复用请求标识，请先核对当前状态。';
}
