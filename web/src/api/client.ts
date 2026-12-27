import type {
  CalendarEventsResponse,
  CalendarSlotsResponse,
  DemoAccountItem,
  DirectoryUser,
  DraftItem,
  HealthResponse,
  InboxResponse,
  LeaveBalance,
  MeResponse,
  OARequestItem,
  PendingActionItem,
  RunDetailResponse,
  RunSummaryItem,
  SessionCreateResponse,
  TripPreviewResponse,
} from '../types';

let csrfToken = '';

export function setCsrfToken(token: string): void {
  csrfToken = token;
}

export function getCsrfToken(): string {
  return csrfToken;
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `idem-${crypto.randomUUID()}`;
  }
  return `idem-${Date.now()}-${Math.random().toString(16).slice(2, 12)}`;
}

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit & { idempotencyKey?: string } = {},
): Promise<T> {
  const { idempotencyKey, ...rest } = init;
  const sessionToken = csrfToken;
  const headers = new Headers(rest.headers);
  const method = (rest.method ?? 'GET').toUpperCase();

  if (!headers.has('Content-Type') && rest.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (method !== 'GET' && method !== 'HEAD') {
    if (csrfToken) {
      headers.set('X-CSRF-Token', csrfToken);
    }
    if (idempotencyKey) {
      headers.set('Idempotency-Key', idempotencyKey);
    }
  }

  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), method === 'GET' ? 20000 : 65000);
  try {
    const resp = await fetch(`/api${path}`, {
      ...rest,
      credentials: 'include',
      headers,
      signal: rest.signal ?? controller.signal,
    });
    if (resp.status === 401 && sessionToken && csrfToken === sessionToken && path !== '/session') {
      setCsrfToken('');
      window.dispatchEvent(new Event('flowpilot:session-expired'));
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => null);
      const detail = body?.detail;
      throw new ApiError(resp.status, typeof detail === 'string' ? detail :
        detail ? JSON.stringify(detail) : `请求未完成（HTTP ${resp.status}）`);
    }
    if (resp.status === 204) return undefined as T;
    return await resp.json() as T;
  } catch (error) {
    if (error instanceof ApiError || rest.signal?.aborted) throw error;
    const reason = controller.signal.aborted ? '请求超时' :
      error instanceof SyntaxError ? '服务返回的数据格式异常' : '网络连接失败';
    const hint = method === 'GET' ? '请稍后重试' : '请先检查操作结果，避免重复提交';
    throw new ApiError(0, reason + '，' + hint);
  } finally {
    window.clearTimeout(timeout);
  }
}

// --- Health & Auth ---

export function fetchHealth(): Promise<HealthResponse> {
  return apiFetch<HealthResponse>('/health');
}

export function fetchDemoAccounts(): Promise<{ enabled: boolean; items: DemoAccountItem[] }> {
  return apiFetch('/demo/accounts');
}

export function fetchDirectoryUsers(): Promise<{ items: DirectoryUser[] }> {
  return apiFetch('/directory/users');
}

export async function loginWithPassword(
  username: string,
  password: string,
): Promise<SessionCreateResponse> {
  const res = await apiFetch<SessionCreateResponse>('/session', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });
  setCsrfToken(res.csrf_token);
  return res;
}

export async function loginDemoAccount(username: string): Promise<SessionCreateResponse> {
  const res = await apiFetch<SessionCreateResponse>('/session', {
    method: 'POST',
    body: JSON.stringify({ username, demo_switch: true }),
  });
  setCsrfToken(res.csrf_token);
  return res;
}

export async function fetchMe(): Promise<MeResponse> {
  const res = await apiFetch<MeResponse>('/me');
  setCsrfToken(res.csrf_token);
  return res;
}

export async function logoutSession(): Promise<void> {
  await apiFetch('/session', { method: 'DELETE' });
  setCsrfToken('');
}

// --- Leave Balance & Requests ---

export function fetchLeaveBalance(year: number): Promise<LeaveBalance> {
  return apiFetch<LeaveBalance>(`/me/leave-balance?year=${year}`);
}

export function fetchMyRequests(params?: {
  request_type?: string;
  status?: string;
}): Promise<{ items: OARequestItem[] }> {
  const sp = new URLSearchParams();
  if (params?.request_type) sp.set('request_type', params.request_type);
  if (params?.status) sp.set('status', params.status);
  const qs = sp.toString();
  return apiFetch(`/requests${qs ? `?${qs}` : ''}`);
}

export function fetchRequestDetail(requestId: string): Promise<OARequestItem> {
  return apiFetch(`/requests/${encodeURIComponent(requestId)}`);
}

export function recoverBlockedRequest(requestId: string): Promise<Record<string, unknown>> {
  return apiFetch(`/requests/${encodeURIComponent(requestId)}/recover`, {
    method: 'POST',
  });
}

export function terminateBlockedRequest(
  requestId: string,
  reasonNote: string,
): Promise<Record<string, unknown>> {
  return apiFetch(`/requests/${encodeURIComponent(requestId)}/terminate`, {
    method: 'POST',
    body: JSON.stringify({ reason_note: reasonNote }),
  });
}

// --- Inbox & Approvals ---

export function fetchInbox(): Promise<InboxResponse> {
  return apiFetch<InboxResponse>('/inbox');
}

// --- Calendar & Trip Preview ---

export function fetchCalendarEvents(params: {
  start_date: string;
  end_date: string;
  user_id?: string;
}): Promise<CalendarEventsResponse> {
  const sp = new URLSearchParams({
    start_date: params.start_date,
    end_date: params.end_date,
  });
  if (params.user_id) sp.set('user_id', params.user_id);
  return apiFetch<CalendarEventsResponse>(`/calendar/events?${sp.toString()}`);
}

export function queryCommonSlots(body: {
  participant_ids: string[];
  start_date: string;
  end_date: string;
  duration_minutes: number;
  max_results?: number;
}): Promise<CalendarSlotsResponse> {
  return apiFetch<CalendarSlotsResponse>('/calendar/slots', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function previewTrip(body: Record<string, unknown>): Promise<TripPreviewResponse> {
  return apiFetch<TripPreviewResponse>('/trips/preview', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

// --- Pending Actions (Shared by Chat & Manual Forms & Approvals) ---

export function createPendingAction(body: {
  action_type: string;
  snapshot_json: Record<string, unknown>;
  target_type?: string | null;
  target_id?: string | null;
  expected_version?: number | null;
  policy_version?: string | null;
  run_id?: string | null;
}): Promise<PendingActionItem> {
  return apiFetch<PendingActionItem>('/actions', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function fetchPendingAction(actionId: string): Promise<PendingActionItem> {
  return apiFetch<PendingActionItem>(`/actions/${encodeURIComponent(actionId)}`);
}

export function resolvePendingAction(
  actionId: string,
  decision: 'confirm' | 'reject',
  idempotencyKey?: string,
): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(
    `/actions/${encodeURIComponent(actionId)}/resolve`,
    {
      method: 'POST',
      idempotencyKey: idempotencyKey ?? generateIdempotencyKey(),
      body: JSON.stringify({ decision }),
    },
  );
}

// --- Drafts ---

export function createDraft(
  draft_type: 'leave' | 'trip' | 'meeting',
  payload_json: Record<string, unknown>,
): Promise<DraftItem> {
  return apiFetch<DraftItem>('/drafts', {
    method: 'POST',
    body: JSON.stringify({ draft_type, payload_json }),
  });
}

export function patchDraft(
  draftId: string,
  body: {
    payload_json?: Record<string, unknown>;
    status?: 'active' | 'submitted' | 'discarded';
    expected_version?: number;
  },
): Promise<DraftItem> {
  return apiFetch<DraftItem>(`/drafts/${encodeURIComponent(draftId)}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
}

// --- Chat Runs, Resume, Cancel & Traces ---

export function createChatRun(body: {
  message: string;
  thread_id?: string | null;
  agent_mode?: 'delegated' | 'single' | null;
  constraints?: Record<string, unknown>;
}): Promise<{ run_id: string; thread_id: string; status: string; revision: number }> {
  return apiFetch('/chat/runs', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function resumeChatRun(
  runId: string,
  body: {
    interrupt_id: string;
    expected_revision: number;
    payload: Record<string, unknown> | string | number;
  },
): Promise<{ run_id: string; status: string; revision: number }> {
  return apiFetch(`/runs/${encodeURIComponent(runId)}/resume`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function cancelChatRun(runId: string): Promise<{ run_id: string; status: string }> {
  return apiFetch(`/runs/${encodeURIComponent(runId)}/cancel`, {
    method: 'POST',
  });
}

export function fetchRunDetail(runId: string): Promise<RunDetailResponse> {
  return apiFetch<RunDetailResponse>(`/runs/${encodeURIComponent(runId)}`);
}

export function fetchMyRuns(): Promise<{ items: RunSummaryItem[] }> {
  return apiFetch<{ items: RunSummaryItem[] }>('/runs');
}
