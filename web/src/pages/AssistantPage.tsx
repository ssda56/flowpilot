import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Collapse,
  Divider,
  Drawer,
  Form,
  Input,
  InputNumber,
  List,
  Radio,
  Row,
  Select,
  Space,
  Steps,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  EditOutlined,
  FormOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  SaveOutlined,
  ArrowUpOutlined, CalendarOutlined, CoffeeOutlined, CarOutlined, BookOutlined,
  StopOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  cancelChatRun,
  createChatRun,
  createDraft,
  createPendingAction,
  fetchPendingAction,
  fetchRunDetail,
  patchDraft,
  previewTrip,
  resumeChatRun,
} from '../api/client';
import { Welcome } from '../components/Welcome';
import { PendingActionCard } from '../components/PendingActionCard';
import type {
  ConflictReport,
  DraftItem,
  HealthResponse,
  PendingActionItem,
  RunDetailResponse,
  RunEventItem,
  TripPreviewResponse,
  UserProfile,
} from '../types';

const QUICK_PROMPTS = [
  {
    label: '请假并处理冲突会议',
    text: '我要在 2027-05-10 到 2027-05-12 请年假并处理冲突会议',
  },
  {
    label: '上海差旅规划',
    text: '帮我规划 2027-06-08 到 2027-06-10 去上海出差',
  },
  {
    label: '多人约会选时段',
    text: '帮我和 E02 在 2027-05-18 约一个 60 分钟的会议',
  },
  {
    label: '查询年假余额与制度',
    text: '查询我 2027 年的年假余额和年假审批制度',
  },
];

const LAST_RUN_STORAGE_KEY = 'fp_last_run_id';

interface AssistantPageProps {
  user: UserProfile;
  health: HealthResponse | null;
  onOpenCalendar: (date: string) => void;
  onOpenRequests: (id?: string) => void;
  onInspectRun: (runId: string) => void;
}

export function AssistantPage({ user, health, onInspectRun, onOpenCalendar, onOpenRequests }: AssistantPageProps) {
  const [inputText, setInputText] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [runDetail, setRunDetail] = useState<RunDetailResponse | null>(null);
  const [liveEvents, setLiveEvents] = useState<RunEventItem[]>([]);
  const [sseState, setSseState] = useState<'idle' | 'connected' | 'reconnecting' | 'closed'>('idle');
  const [actionItems, setActionItems] = useState<PendingActionItem[]>([]);
  const [actionSummaries, setActionSummaries] = useState<Record<string, string>>({});

  // Interrupt controls
  const [clarifyAnswer, setClarifyAnswer] = useState('');
  const [selectedSlotIdx, setSelectedSlotIdx] = useState<number>(0);

  // Manual form drawer + Draft state
  const [manualOpen, setManualOpen] = useState(false);
  const [manualActions, setManualActions] = useState<PendingActionItem[]>([]);
  const [activeDraft, setActiveDraft] = useState<DraftItem | null>(null);
  const [tripPreview, setTripPreview] = useState<TripPreviewResponse | null>(null);
  const [leaveForm] = Form.useForm();
  const [tripForm] = Form.useForm();
  const [meetingForm] = Form.useForm();

  const esRef = useRef<EventSource | null>(null);

  const closeStream = useCallback(() => {
    if (esRef.current) {
      esRef.current.close();
      esRef.current = null;
    }
  }, []);

  const hydrateRunSnapshot = useCallback(async (runId: string) => {
    try {
      const detail = await fetchRunDetail(runId);
      setRunDetail(detail);
      setLiveEvents(detail.events);

      const out = detail.output_json ?? {};
      const cardMeta = Array.isArray(out.action_cards)
        ? (out.action_cards as Array<{ action_id: string; summary?: string }>)
        : [];
      const sumMap: Record<string, string> = {};
      for (const c of cardMeta) {
        if (c.action_id && c.summary) sumMap[c.action_id] = c.summary;
      }
      setActionSummaries(sumMap);

      if (detail.pending_action_ids.length > 0) {
        const fetched = await Promise.all(
          detail.pending_action_ids.map((id) => fetchPendingAction(id).catch(() => null)),
        );
        setActionItems(fetched.filter((x): x is PendingActionItem => x !== null));
      } else {
        setActionItems([]);
      }
      return detail;
    } catch {
      return null;
    }
  }, []);

  const connectSse = useCallback(
    (runId: string) => {
      closeStream();
      setSseState('connected');
      const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`, {
        withCredentials: true,
      });
      esRef.current = es;

      const handleEvent = (ev: MessageEvent) => {
        try {
          const parsed = JSON.parse(ev.data) as RunEventItem;
          setLiveEvents((prev) => {
            if (prev.some((p) => p.seq === parsed.seq)) return prev;
            return [...prev, parsed];
          });
          if (
            parsed.event_type === 'run.completed' ||
            parsed.event_type === 'run.interrupt' ||
            parsed.event_type === 'run.failed' ||
            parsed.event_type === 'run.cancelled'
          ) {
            closeStream();
            setSseState('closed');
            void hydrateRunSnapshot(runId);
          }
        } catch {
          // ignore malformed keepalive
        }
      };

      for (const eventName of [
        'run.queued',
        'run.running',
        'run.interrupt',
        'run.completed',
        'run.failed',
        'run.cancelled',
        'message',
      ]) {
        es.addEventListener(eventName, handleEvent as EventListener);
      }

      es.onerror = () => {
        closeStream();
        setSseState('reconnecting');
        // Automatic snapshot recovery on disconnect
        void hydrateRunSnapshot(runId).then((snap) => {
          if (snap && (snap.status === 'queued' || snap.status === 'running')) {
            window.setTimeout(() => connectSse(runId), 800);
          } else {
            setSseState('closed');
          }
        });
      };
    },
    [closeStream, hydrateRunSnapshot],
  );

  // Restore last run snapshot on mount (supports disconnect/reload recovery)
  useEffect(() => {
    const savedRunId = sessionStorage.getItem(LAST_RUN_STORAGE_KEY);
    if (savedRunId) {
      void hydrateRunSnapshot(savedRunId).then((snap) => {
        if (!snap) {
          sessionStorage.removeItem(LAST_RUN_STORAGE_KEY);
        } else if (snap.status === 'queued' || snap.status === 'running') {
          connectSse(savedRunId);
        }
      });
    }
    return () => closeStream();
  }, [closeStream, connectSse, hydrateRunSnapshot]);

  const handleSend = async (customText?: string) => {
    const text = (customText ?? inputText).trim();
    if (!text) return;
    setSubmitting(true);
    setActionItems([]);
    setLiveEvents([]);
    setClarifyAnswer('');
    setSelectedSlotIdx(0);
    try {
      const created = await createChatRun({ message: text });
      sessionStorage.setItem(LAST_RUN_STORAGE_KEY, created.run_id);
      if (!customText) setInputText('');
      connectSse(created.run_id);
      // Also poll snapshot shortly in case run completes faster than EventSource connects
      window.setTimeout(() => {
        void hydrateRunSnapshot(created.run_id);
      }, 350);
    } catch (err) {
      const detail = err instanceof ApiError ? `[${err.status}] ${err.detail}` : String(err);
      message.error(detail);
    } finally {
      setSubmitting(false);
    }
  };

  const handleResumeInterrupt = async (payload: Record<string, unknown> | string | number) => {
    if (!runDetail || !runDetail.interrupt_id) return;
    setResuming(true);
    try {
      await resumeChatRun(runDetail.id, {
        interrupt_id: runDetail.interrupt_id,
        expected_revision: runDetail.revision,
        payload,
      });
      setClarifyAnswer('');
      connectSse(runDetail.id);
      window.setTimeout(() => {
        void hydrateRunSnapshot(runDetail.id);
      }, 350);
    } catch (err) {
      const detail = err instanceof ApiError ? `[${err.status}] ${err.detail}` : String(err);
      message.error(detail);
    } finally {
      setResuming(false);
    }
  };

  const handleCancelRun = async () => {
    if (!runDetail) return;
    try {
      await cancelChatRun(runDetail.id);
      closeStream();
      await hydrateRunSnapshot(runDetail.id);
      message.info('已取消当前运行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  // --- Manual Form & Draft handlers (share exact same PendingActionCard service) ---

  const handleSaveDraft = async (
    draftType: 'leave' | 'trip' | 'meeting',
    payload: Record<string, unknown>,
  ) => {
    try {
      if (activeDraft && activeDraft.draft_type === draftType) {
        const updated = await patchDraft(activeDraft.id, {
          payload_json: payload,
          expected_version: activeDraft.version,
        });
        setActiveDraft(updated);
        message.success(`草案 ${updated.id} 已更新 (v${updated.version})`);
      } else {
        const created = await createDraft(draftType, payload);
        setActiveDraft(created);
        message.success(`已保存可编辑草案 ${created.id}`);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleManualLeaveSubmit = async (vals: {
    start_date: string;
    end_date: string;
    reason: string;
  }) => {
    try {
      const act = await createPendingAction({
        action_type: 'leave.submit',
        snapshot_json: {
          start_date: vals.start_date,
          end_date: vals.end_date,
          reason: vals.reason,
        },
      });
      setManualActions((prev) => [act, ...prev]);
      setManualOpen(false);
      message.success('已生成年假确认卡，请核对后点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleTripPreview = async () => {
    const vals = tripForm.getFieldsValue();
    try {
      const res = await previewTrip({
        start_date: vals.start_date,
        end_date: vals.end_date,
        departure_city: vals.departure_city,
        destination_city: vals.destination_city,
        hotel_nights: vals.hotel_nights,
        hotel_unit_price: vals.hotel_unit_price ?? 0,
        budget_limit: vals.budget_limit || undefined,
        cost_items: vals.ticket_cost
          ? [{ name: '往返交通', amount: vals.ticket_cost }]
          : [],
      });
      setTripPreview(res);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleManualTripSubmit = async (vals: {
    start_date: string;
    end_date: string;
    departure_city: string;
    destination_city: string;
    hotel_nights: number;
    hotel_unit_price: number;
    ticket_cost: number;
    budget_limit?: number;
    reason: string;
  }) => {
    try {
      const act = await createPendingAction({
        action_type: 'trip.submit',
        snapshot_json: {
          start_date: vals.start_date,
          end_date: vals.end_date,
          departure_city: vals.departure_city,
          destination_city: vals.destination_city,
          hotel_nights: vals.hotel_nights,
          hotel_unit_price: String(vals.hotel_unit_price ?? 0),
          budget_limit: vals.budget_limit ? String(vals.budget_limit) : undefined,
          cost_items: [{ name: '往返交通', amount: String(vals.ticket_cost ?? 0) }],
          reason: vals.reason,
        },
      });
      setManualActions((prev) => [act, ...prev]);
      setManualOpen(false);
      message.success('已生成差旅确认卡，请核对后点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleManualMeetingSubmit = async (vals: {
    title: string;
    start_at: string;
    end_at: string;
    participant_ids: string[];
    location?: string;
  }) => {
    try {
      const act = await createPendingAction({
        action_type: 'meeting.create',
        snapshot_json: {
          title: vals.title,
          start_at: vals.start_at,
          end_at: vals.end_at,
          participant_ids: vals.participant_ids,
          location: vals.location || '线上会议室',
        },
      });
      setManualActions((prev) => [act, ...prev]);
      setManualOpen(false);
      message.success('已生成创建会议确认卡，请核对后点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const output = runDetail?.output_json ?? {};
  const interruptPayload =
    runDetail?.status === 'waiting_interrupt'
      ? (output.interrupt as Record<string, unknown> | undefined)
      : undefined;
  const conflicts = output.conflicts as ConflictReport | undefined;
  const travelPlan = output.travel_plan as Record<string, unknown> | undefined;
  const evidences = Array.isArray(output.evidences)
    ? (output.evidences as Array<Record<string, unknown>>)
    : [];
  const summaryText = typeof output.summary === 'string' ? output.summary : '';

  const isRunning = runDetail?.status === 'queued' || runDetail?.status === 'running';

  const composer = (
    <>
      <div className="fp-composer">
        <Input.TextArea
          variant="borderless"
          autoSize={{minRows: runDetail ? 1 : 3, maxRows: 7}}
          value={inputText}
          aria-label="办公需求"
          onChange={e => setInputText(e.target.value)}
          onPressEnter={e => {
            if (e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            if (!isRunning && !submitting) void handleSend();
          }}
          placeholder="说说你要办的事，例如「下周一请假，帮我看看有没有冲突」"
          disabled={submitting || isRunning}
          data-testid="chat-input"
        />
        <div className="fp-line">
          <Button icon={<FormOutlined />} data-testid="open-manual-form-btn" onClick={() => setManualOpen(true)}>手动填写</Button>
          <Space>
            {isRunning ? <Button danger icon={<StopOutlined />} onClick={() => void handleCancelRun()}>取消</Button> :
              <span className="fp-desk fp-hint">Enter 发送</span>}
            <Button type="primary" aria-label="发送" className="fp-send" icon={<ArrowUpOutlined />}
              loading={submitting} disabled={isRunning || !inputText.trim()}
              data-testid="chat-send-btn" onClick={() => void handleSend()} />
          </Space>
        </div>
      </div>
      <div className={runDetail ? 'fp-quick compact' : 'fp-quick'}>
        {[
          {prompt: QUICK_PROMPTS[0], title:'请年假', hint:'核对余额与冲突', icon: <CoffeeOutlined />, color:''},
          {prompt: QUICK_PROMPTS[2], title:'安排会议', hint:'查找共同空闲', icon:<CalendarOutlined />,color:'teal'},
          {prompt: QUICK_PROMPTS[1], title:'规划差旅', hint:'查询路线和预算', icon:<CarOutlined />, color:'purple'},
          {prompt: QUICK_PROMPTS[3], title:'查询制度', hint:'查看适用条款', icon:<BookOutlined />, color:'amber'},
        ].map(({prompt,title,hint,icon,color}) =>
          <button key={title} onClick={() => setInputText(prompt.text)} disabled={isRunning || submitting}
            data-testid={`quick-prompt-${prompt.label}`}>
            <span className={'fp-tile '+color}>{icon}</span>
            <span><strong>{title}</strong><small>{hint}</small></span>
          </button>)}
      </div>
    </>
  );

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      {!runDetail && !manualActions.length ? (
        <Welcome name={user.display_name} onOpenCalendar={onOpenCalendar} onOpenRequests={onOpenRequests}>{composer}</Welcome>
      ) : <>
        {composer}
        {runDetail && <div className="fp-line fp-task-heading">
          <h2>当前任务</h2>
          <Space wrap>
            <Button icon={<ReloadOutlined />} onClick={() => void hydrateRunSnapshot(runDetail.id)}>刷新</Button>
            <Button icon={<NodeIndexOutlined />} data-testid="inspect-run-trace-btn" onClick={() => onInspectRun(runDetail.id)}>执行详情</Button>
            {!isRunning && !runDetail.interrupt_id && !manualActions.length && <Button onClick={() => {
              sessionStorage.removeItem(LAST_RUN_STORAGE_KEY);
              setRunDetail(null);
            }}>返回首页</Button>}
          </Space>
        </div>}
      </>}
      {/* Live SSE progress & Run result */}
      {runDetail && (
        <Row gutter={16}>
          <Col xs={24} lg={8}>
            <Card
              className="fp-card"
              size="small"
              title="任务进度"
              extra={
                <Tag
                  color={
                    sseState === 'connected'
                      ? 'processing'
                      : sseState === 'reconnecting'
                        ? 'warning'
                        : 'default'
                  }
                >
                  {{ idle:'等待中', connected:'实时更新', reconnecting:'重连中', closed:'已断开' }[sseState]}
                </Tag>
              }
            >
              <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 12 }}>
                输入：{runDetail.input_text}
              </Typography.Paragraph>
              <div aria-live="polite" className="fp-progress">
                {runDetail.status === 'waiting_interrupt' ? '等待你补充信息'
                  : isRunning ? '正在处理请求…' : runDetail.status === 'completed' ? '处理完成，请核对结果'
                  : runDetail.status === 'cancelled' ? '任务已取消' : runDetail.status === 'failed' ? '任务未完成' : runDetail.status}
              </div>
              <details className="fp-details"><summary>查看步骤（{liveEvents.length}）</summary>
              <Steps
                direction="vertical"
                size="small"
                current={Math.max(0, liveEvents.length - 1)}
                items={liveEvents.map((ev) => ({
                  title: <span className="fp-mono">{ev.event_type}</span>,
                  description: (
                    <Typography.Text type="secondary" className="fp-mono">
                      #{ev.seq} {JSON.stringify(ev.payload)}
                    </Typography.Text>
                  ),
                  status:
                    ev.event_type === 'run.failed'
                      ? 'error'
                      : ev.event_type === 'run.completed'
                        ? 'finish'
                        : 'process',
                }))}
              />
              </details>
              {runDetail.error_code && (
                <Alert
                  type="error"
                  showIcon
                  message={`运行异常: ${runDetail.error_code}`}
                  description={runDetail.error_message}
                  style={{ marginTop: 12 }}
                />
              )}
            </Card>
          </Col>

          <Col xs={24} lg={16}>
            <Space direction="vertical" size={16} style={{ width: '100%' }}>
              {/* Interrupt Card (clarify / select_slot) */}
              {interruptPayload && (
                <Card
                  className="fp-card"
                  style={{ borderColor: '#f59e0b', background: '#fffbeb' }}
                  data-testid="interrupt-card"
                  title={
                    <Space>
                      <Tag color="warning">需要补充信息</Tag>
                      <span className="fp-mono">{runDetail.interrupt_id}</span>
                      <Tag>rev {runDetail.revision}</Tag>
                    </Space>
                  }
                >
                  <Typography.Paragraph strong>
                    {String(interruptPayload.question ?? '请补充信息以继续执行：')}
                  </Typography.Paragraph>

                  {interruptPayload.interrupt_type === 'select_slot' &&
                  Array.isArray(interruptPayload.options) ? (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <Radio.Group
                        value={selectedSlotIdx}
                        onChange={(e) => setSelectedSlotIdx(e.target.value)}
                        style={{ width: '100%' }}
                      >
                        <Space direction="vertical" style={{ width: '100%' }}>
                          {(
                            interruptPayload.options as Array<{
                              start_at: string;
                              end_at: string;
                            }>
                          ).map((slot, idx) => (
                            <Radio
                              key={`${slot.start_at}-${idx}`}
                              value={idx}
                              data-testid={`slot-option-${idx}`}
                            >
                              <span className="fp-mono">
                                方案 {idx + 1}: {slot.start_at} ~ {slot.end_at}
                              </span>
                            </Radio>
                          ))}
                        </Space>
                      </Radio.Group>
                      <Button
                        type="primary"
                        loading={resuming}
                        data-testid="interrupt-resume-btn"
                        onClick={() => {
                          const opts = interruptPayload.options as Array<{
                            start_at: string;
                            end_at: string;
                          }>;
                          const chosen = opts[selectedSlotIdx] ?? opts[0];
                          void handleResumeInterrupt({
                            slot_index: selectedSlotIdx,
                            start_at: chosen.start_at,
                            end_at: chosen.end_at,
                          });
                        }}
                      >
                        确认选择该时段并继续
                      </Button>
                    </Space>
                  ) : (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      {Array.isArray(interruptPayload.options) &&
                        interruptPayload.options.length > 0 && (
                          <Space wrap>
                            {(interruptPayload.options as unknown[]).map((opt, idx) => (
                              <Button
                                key={idx}
                                size="small"
                                onClick={() => setClarifyAnswer(String(opt))}
                              >
                                {String(opt)}
                              </Button>
                            ))}
                          </Space>
                        )}
                      <Space.Compact style={{ width: '100%' }}>
                        <Input
                          value={clarifyAnswer}
                          onChange={(e) => setClarifyAnswer(e.target.value)}
                          placeholder="输入补充说明（例如：2027-05-10 到 2027-05-12）"
                          data-testid="clarify-input"
                        />
                        <Button
                          type="primary"
                          loading={resuming}
                          disabled={!clarifyAnswer.trim()}
                          data-testid="interrupt-resume-btn"
                          onClick={() =>
                            void handleResumeInterrupt({ answer: clarifyAnswer.trim() })
                          }
                        >
                          提交并继续
                        </Button>
                      </Space.Compact>
                    </Space>
                  )}
                </Card>
              )}

              {/* Summary & Conflict Report */}
              {summaryText && (
                <Card
                  className="fp-card"
                  size="small"
                  title="处理结果"
                  data-testid="run-summary-card"
                >
                  <Typography.Paragraph style={{ fontSize: 15, marginBottom: 12 }}>
                    {summaryText}
                  </Typography.Paragraph>

                  {conflicts && (
                    <Alert
                      type={
                        conflicts.decision === 'BLOCK'
                          ? 'error'
                          : conflicts.decision === 'WARN'
                            ? 'warning'
                            : 'success'
                      }
                      showIcon
                      message={`日程检查：${conflicts.decision === 'ALLOW' ? '无冲突' : conflicts.decision === 'BLOCK' ? '需解决冲突' : '请留意'}`}
                      description={
                        conflicts.items.length > 0 ? (
                          <ul style={{ margin: '4px 0 0 16px', padding: 0 }}>
                            {conflicts.items.map((item, idx) => (
                              <li key={idx}>
                                <Tag
                                  color={
                                    item.severity === 'BLOCK'
                                      ? 'red'
                                      : item.severity === 'WARN'
                                        ? 'orange'
                                        : 'green'
                                  }
                                >
                                  {item.severity}
                                </Tag>
                                <span className="fp-mono">{item.code}</span>：{item.message}
                              </li>
                            ))}
                          </ul>
                        ) : (
                          '未发现冲突，满足提交条件。'
                        )
                      }
                      style={{ marginBottom: 12 }}
                    />
                  )}

                  {travelPlan && (
                    <Alert
                      type="info"
                      showIcon
                      message={
                        <Space>
                          <span>差旅市内行程建议（{String(travelPlan.city ?? '')}）</span>
                          <Tag color={health?.modes.travel_mode === 'live' ? 'green' : 'gold'}>
                            {health?.modes.travel_mode === 'live'
                              ? '实时查询 (Live)'
                              : '回放数据 (Replay)'}
                          </Tag>
                        </Space>
                      }
                      description={
                        <Space direction="vertical" size={2}>
                          <span>
                            市内通勤约 <strong>{String(travelPlan.commute_minutes ?? 0)}</strong> 分钟
                            （出行方式：{String(travelPlan.mode ?? 'transit')}）
                          </span>
                          {travelPlan.weather_summary != null && (
                            <span>
                              天气参考：{String(travelPlan.weather_summary)}（状态：
                              {String(travelPlan.weather_status ?? 'UNKNOWN')}）
                            </span>
                          )}
                        </Space>
                      }
                      style={{ marginBottom: 12 }}
                    />
                  )}

                  {evidences.length > 0 && (
                    <Collapse
                      size="small"
                      items={[
                        {
                          key: 'evidences',
                          label: `制度依据（命中 ${evidences.length} 条）`,
                          children: (
                            <List
                              size="small"
                              dataSource={evidences}
                              renderItem={(ev) => (
                                <List.Item>
                                  <Space direction="vertical" size={2}>
                                    <Typography.Text strong>
                                      {String(ev.heading ?? ev.clause_id ?? '制度条款')}
                                    </Typography.Text>
                                    <Typography.Text type="secondary">
                                      {String(ev.content ?? '')}
                                    </Typography.Text>
                                  </Space>
                                </List.Item>
                              )}
                            />
                          ),
                        },
                      ]}
                    />
                  )}
                </Card>
              )}

              {/* Independent Pending Action Cards from Run */}
              {actionItems.length > 0 && (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  <Typography.Text strong>
                    请分别确认以下操作（{actionItems.length} 项）
                  </Typography.Text>
                  {actionItems.map((act) => (
                    <PendingActionCard
                      key={act.id}
                      action={act}
                      summary={actionSummaries[act.id]}
                    />
                  ))}
                </Space>
              )}
            </Space>
          </Col>
        </Row>
      )}

      {/* Manual Form Actions (created outside chat, using the exact same PendingActionCard) */}
      {manualActions.length > 0 && (
        <Card className="fp-card" size="small" title="手动填写 · 待确认">
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            {manualActions.map((act) => (
              <PendingActionCard key={act.id} action={act} />
            ))}
          </Space>
        </Card>
      )}

      {/* Manual Form & Editable Draft Drawer */}
      <Drawer
        title="手动填写与草案"
        width={640}
        open={manualOpen}
        onClose={() => setManualOpen(false)}
      >
        {activeDraft && (
          <Alert
            type="info"
            showIcon
            icon={<EditOutlined />}
            message={`当前已保存草案：${activeDraft.id}（类型: ${activeDraft.draft_type}，v${activeDraft.version}）`}
            style={{ marginBottom: 16 }}
          />
        )}

        <Tabs
          items={[
            {
              key: 'leave',
              label: '年假申请',
              children: (
                <Form
                  form={leaveForm}
                  layout="vertical"
                  initialValues={{
                    start_date: '2027-05-10',
                    end_date: '2027-05-12',
                    reason: '家庭休假',
                  }}
                  onFinish={handleManualLeaveSubmit}
                >
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="start_date" label="开始日期" rules={[{ required: true }]}>
                        <Input placeholder="YYYY-MM-DD" />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="end_date" label="结束日期" rules={[{ required: true }]}>
                        <Input placeholder="YYYY-MM-DD" />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Form.Item name="reason" label="请假事由" rules={[{ required: true }]}>
                    <Input.TextArea rows={2} />
                  </Form.Item>
                  <Space>
                    <Button
                      icon={<SaveOutlined />}
                      onClick={() => void handleSaveDraft('leave', leaveForm.getFieldsValue())}
                    >
                      保存草案
                    </Button>
                    <Button type="primary" htmlType="submit" data-testid="manual-leave-submit">
                      生成年假确认卡
                    </Button>
                  </Space>
                </Form>
              ),
            },
            {
              key: 'trip',
              label: '差旅申请与预算试算',
              children: (
                <Form
                  form={tripForm}
                  layout="vertical"
                  initialValues={{
                    start_date: '2027-06-08',
                    end_date: '2027-06-10',
                    departure_city: '北京',
                    destination_city: '上海',
                    hotel_nights: 2,
                    hotel_unit_price: 550,
                    ticket_cost: 1100,
                    budget_limit: 4000,
                    reason: '上海客户方案评审',
                  }}
                  onFinish={handleManualTripSubmit}
                >
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="start_date" label="出发日期" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="end_date" label="返程日期" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="departure_city" label="出发城市" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="destination_city" label="目的城市" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Row gutter={12}>
                    <Col xs={24} sm={8}>
                      <Form.Item name="hotel_nights" label="住宿晚数">
                        <InputNumber min={0} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={8}>
                      <Form.Item name="hotel_unit_price" label="每晚房价 (¥)">
                        <InputNumber min={0} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={8}>
                      <Form.Item name="ticket_cost" label="往返交通 (¥)">
                        <InputNumber min={0} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="budget_limit" label="自设预算上限 (¥)">
                        <InputNumber min={1} style={{ width: '100%' }} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="reason" label="出差事由" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Space>
                    <Button onClick={() => void handleTripPreview()} data-testid="trip-preview-btn">
                      费用与冲突试算
                    </Button>
                    <Button
                      icon={<SaveOutlined />}
                      onClick={() => void handleSaveDraft('trip', tripForm.getFieldsValue())}
                    >
                      保存草案
                    </Button>
                    <Button type="primary" htmlType="submit" data-testid="manual-trip-submit">
                      生成差旅确认卡
                    </Button>
                  </Space>

                  {tripPreview && (
                    <>
                      <Divider />
                      <Alert
                        type={
                          tripPreview.conflicts.decision === 'BLOCK'
                            ? 'error'
                            : tripPreview.conflicts.decision === 'WARN'
                              ? 'warning'
                              : 'success'
                        }
                        showIcon
                        message={`试算总费用 ¥${tripPreview.costs.grand_total}（住宿 ¥${tripPreview.costs.hotel_total} + 补贴 ¥${tripPreview.costs.allowance_total} + 交通 ¥${tripPreview.costs.items_total}）· 裁决：${tripPreview.conflicts.decision}`}
                        description={
                          tripPreview.conflicts.items.length > 0
                            ? tripPreview.conflicts.items.map((i) => `${i.code}: ${i.message}`).join('；')
                            : `住宿上限 ¥${tripPreview.costs.hotel_cap}/晚，硬预算上限 ¥${tripPreview.costs.hard_budget_cap}`
                        }
                      />
                    </>
                  )}
                </Form>
              ),
            },
            {
              key: 'meeting',
              label: '创建会议',
              children: (
                <Form
                  form={meetingForm}
                  layout="vertical"
                  initialValues={{
                    title: '周度协同评审',
                    start_at: '2027-05-18T10:00:00+08:00',
                    end_at: '2027-05-18T11:00:00+08:00',
                    participant_ids: ['E01', 'E02'],
                    location: '线上会议室',
                  }}
                  onFinish={handleManualMeetingSubmit}
                >
                  <Form.Item name="title" label="会议主题" rules={[{ required: true }]}>
                    <Input />
                  </Form.Item>
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="start_at" label="开始时间 (ISO+08:00)" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="end_at" label="结束时间 (ISO+08:00)" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Form.Item name="participant_ids" label="参会人 ID">
                    <Select
                      mode="tags"
                      options={[
                        { value: 'E01', label: 'E01 张伟' },
                        { value: 'E02', label: 'E02 李娜' },
                        { value: 'M01', label: 'M01 陈明' },
                        { value: 'M02', label: 'M02 林岚' },
                        { value: 'H01', label: 'H01 周雪' },
                      ]}
                    />
                  </Form.Item>
                  <Form.Item name="location" label="地点">
                    <Input />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" data-testid="manual-meeting-submit">
                    生成会议确认卡
                  </Button>
                </Form>
              ),
            },
          ]}
        />
      </Drawer>
    </Space>
  );
}
