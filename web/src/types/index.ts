export interface HealthResponse {
  status: 'ok' | 'degraded' | 'unhealthy' | string;
  modes: {
    llm_provider: string;
    agent_mode: string;
    travel_mode: string;
    langfuse_enabled: boolean;
  };
  components: Record<string, string>;
}

export interface UserProfile {
  id: string;
  username: string;
  display_name: string;
  email: string;
  role: string;
  roles: string[];
  department_id: string;
  department_name: string;
  manager_id: string | null;
  managed_department_ids: string[];
  hr_scope_department_ids: string[];
}

export interface MeResponse extends UserProfile {
  csrf_token: string;
  session_expires_at: string;
}

export interface SessionCreateResponse {
  user: UserProfile;
  csrf_token: string;
  expires_at: string;
}

export interface DemoAccountItem {
  id: string;
  username: string;
  display_name: string;
  role: string;
  roles: string[];
  department_id: string;
  department_name: string;
}

export interface DirectoryUser {
  id: string;
  display_name: string;
  department_id: string;
  department_name: string;
  role: string;
  calendar_visibility: string;
}

export interface LeaveBalance {
  employee_id: string;
  year: number;
  total_days: number;
  used_days: number;
  pending_days: number;
  remaining_days: number;
  version: number;
  updated_at: string;
}

export interface RequestApprovalItem {
  step_order: number;
  approver_role: string;
  approver_id: string | null;
  decision: string;
  comment: string | null;
  decided_at: string | null;
}

export interface OARequestItem {
  id: string;
  request_type: 'leave' | 'trip' | string;
  employee_id: string;
  employee_name?: string;
  department_id: string;
  status: string;
  processing_status: string;
  blocked_reason: string | null;
  blocked_at: string | null;
  blocked_detail: string | null;
  start_date: string;
  end_date: string;
  workdays: number | null;
  reason: string;
  departure_city: string | null;
  destination_city: string | null;
  transport_arrival_at: string | null;
  transport_return_at: string | null;
  estimated_cost: string;
  budget_limit: string | null;
  policy_version: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  approvals?: RequestApprovalItem[];
}

export interface PendingActionItem {
  id: string;
  run_id: string | null;
  actor_id: string;
  action_type: string;
  target_type: string | null;
  target_id: string | null;
  expected_version: number | null;
  policy_version: string | null;
  snapshot_json: Record<string, unknown>;
  status: string;
  idempotency_key: string | null;
  result_json: Record<string, unknown> | null;
  expires_at: string;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RescheduleRequestItem {
  id: string;
  meeting_id: string;
  requester_id: string;
  proposed_start_at: string;
  proposed_end_at: string;
  reason: string;
  status: string;
  version: number;
}

export interface InboxResponse {
  pending_approvals: OARequestItem[];
  blocked_requests: OARequestItem[];
  pending_reschedule_requests: RescheduleRequestItem[];
  pending_actions: PendingActionItem[];
}

export interface CalendarEventItem {
  event_type: 'meeting' | 'leave' | 'trip' | 'busy' | string;
  id: string | null;
  title: string;
  location?: string | null;
  organizer_id?: string | null;
  status?: string | null;
  start_at: string;
  end_at: string;
  version?: number | null;
}

export interface CalendarEventsResponse {
  user_id: string;
  visibility: string;
  events: CalendarEventItem[];
}

export interface CommonSlot {
  start_at: string;
  end_at: string;
}

export interface CalendarSlotsResponse {
  participant_ids: string[];
  duration_minutes: number;
  slots: CommonSlot[];
}

export interface ConflictItem {
  code: string;
  severity: 'ALLOW' | 'WARN' | 'BLOCK' | string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ConflictReport {
  decision: 'ALLOW' | 'WARN' | 'BLOCK' | string;
  items: ConflictItem[];
}

export interface TripPreviewResponse {
  trip_days: number;
  hotel_nights: number;
  costs: {
    items_total: string;
    hotel_total: string;
    allowance_total: string;
    grand_total: string;
    currency: string;
    hard_budget_cap: string;
    hotel_cap: string;
  };
  arrival_check: {
    is_late_risk: boolean;
    is_hard_late: boolean;
    slack_minutes: number;
    earliest_arrival_at_venue: string;
    buffer_minutes: number;
  } | null;
  conflicts: ConflictReport;
}

export interface DraftItem {
  id: string;
  user_id: string;
  draft_type: 'leave' | 'trip' | 'meeting';
  payload_json: Record<string, unknown>;
  status: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface RunEventItem {
  seq: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at?: string;
}

export interface CallTraceItem {
  id: number;
  agent_name: string;
  call_type: string;
  target_name: string;
  status: string;
  latency_ms: number;
  input_summary: Record<string, unknown>;
  output_summary: Record<string, unknown>;
}

export interface RunSummaryItem {
  id: string;
  thread_id: string;
  route: string | null;
  status: string;
  revision: number;
  input_text: string;
  error_code: string | null;
  tracing_degraded: boolean;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface RunDetailResponse {
  id: string;
  thread_id: string;
  user_id: string;
  route: string | null;
  status: string;
  interrupt_id: string | null;
  revision: number;
  input_text: string;
  output_json: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
  tracing_degraded: boolean;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  events: RunEventItem[];
  call_traces: CallTraceItem[];
  pending_action_ids: string[];
}
