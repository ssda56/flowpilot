import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Row,
  Select,
  Space,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  CalendarOutlined,
  ClockCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  createPendingAction,
  fetchCalendarEvents,
  fetchDirectoryUsers,
  queryCommonSlots,
} from '../api/client';
import { PendingActionCard } from '../components/PendingActionCard';
import type {
  CalendarEventItem,
  CommonSlot,
  DirectoryUser,
  PendingActionItem,
  UserProfile,
} from '../types';

function addDaysIso(isoDate: string, delta: number): string {
  const [y, m, d] = isoDate.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + delta));
  return dt.toISOString().slice(0, 10);
}

function getWeekDates(weekStartIso: string): string[] {
  return Array.from({ length: 7 }, (_, i) => addDaysIso(weekStartIso, i));
}

function formatLocalTime(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai',
  });
}

function toShanghaiDate(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(0, 10);
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(dt);
  return parts;
}

interface CalendarPageProps {
  user: UserProfile;
}

export function CalendarPage({ user }: CalendarPageProps) {
  const [weekStart, setWeekStart] = useState('2027-05-10');
  const [targetUserId, setTargetUserId] = useState<string>(user.id);
  const [visibility, setVisibility] = useState<string>('title_visible');
  const [events, setEvents] = useState<CalendarEventItem[]>([]);
  const [directory, setDirectory] = useState<DirectoryUser[]>([]);
  const [loading, setLoading] = useState(false);

  // Common slots finder
  const [slotParticipants, setSlotParticipants] = useState<string[]>([user.id, 'E02']);
  const [slotStartDate, setSlotStartDate] = useState('2027-05-18');
  const [slotEndDate, setSlotEndDate] = useState('2027-05-20');
  const [slotDuration, setSlotDuration] = useState(60);
  const [foundSlots, setFoundSlots] = useState<CommonSlot[]>([]);
  const [findingSlots, setFindingSlots] = useState(false);

  // Action modal & pending action cards
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [moveModalEvent, setMoveModalEvent] = useState<CalendarEventItem | null>(null);
  const [rescheduleModalEvent, setRescheduleModalEvent] = useState<CalendarEventItem | null>(null);
  const [pendingActions, setPendingActions] = useState<PendingActionItem[]>([]);

  const [createForm] = Form.useForm();
  const [moveForm] = Form.useForm();
  const [rescheduleForm] = Form.useForm();

  const weekDates = getWeekDates(weekStart);
  const weekEnd = weekDates[6];

  const loadEvents = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchCalendarEvents({
        start_date: weekStart,
        end_date: weekEnd,
        user_id: targetUserId,
      });
      setEvents(res.events);
      setVisibility(res.visibility);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setLoading(false);
    }
  }, [targetUserId, weekEnd, weekStart]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    fetchDirectoryUsers()
      .then((res) => setDirectory(res.items))
      .catch(() => setDirectory([]));
  }, []);

  const handleFindSlots = async () => {
    setFindingSlots(true);
    try {
      const res = await queryCommonSlots({
        participant_ids: slotParticipants,
        start_date: slotStartDate,
        end_date: slotEndDate,
        duration_minutes: slotDuration,
        max_results: 3,
      });
      setFoundSlots(res.slots);
      if (res.slots.length === 0) {
        message.warning('该日期范围内未找到满足所有参会人的共同空闲时段');
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setFindingSlots(false);
    }
  };

  const openCreateFromSlot = (slot: CommonSlot) => {
    createForm.setFieldsValue({
      title: '多方协同讨论会',
      start_at: slot.start_at,
      end_at: slot.end_at,
      participant_ids: slotParticipants,
      location: '线上会议室',
    });
    setCreateModalOpen(true);
  };

  const handleCreateMeetingAction = async (vals: {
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
      setPendingActions((prev) => [act, ...prev]);
      setCreateModalOpen(false);
      message.success('已生成创建会议确认卡，请确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleMoveMeetingAction = async (vals: { start_at: string; end_at: string }) => {
    if (!moveModalEvent?.id) return;
    try {
      const act = await createPendingAction({
        action_type: 'meeting.move',
        target_type: 'meeting',
        target_id: moveModalEvent.id,
        expected_version: moveModalEvent.version ?? undefined,
        snapshot_json: {
          meeting_id: moveModalEvent.id,
          start_at: vals.start_at,
          end_at: vals.end_at,
        },
      });
      setPendingActions((prev) => [act, ...prev]);
      setMoveModalEvent(null);
      message.success('已生成会议改期确认卡');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleCancelMeetingAction = async (ev: CalendarEventItem) => {
    if (!ev.id) return;
    try {
      const act = await createPendingAction({
        action_type: 'meeting.cancel',
        target_type: 'meeting',
        target_id: ev.id,
        expected_version: ev.version ?? undefined,
        snapshot_json: {
          meeting_id: ev.id,
          title: ev.title,
        },
      });
      setPendingActions((prev) => [act, ...prev]);
      message.success('已生成取消会议确认卡');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleRescheduleReqAction = async (vals: {
    proposed_start_at: string;
    proposed_end_at: string;
    reason: string;
  }) => {
    if (!rescheduleModalEvent?.id) return;
    try {
      const act = await createPendingAction({
        action_type: 'reschedule.request',
        target_type: 'meeting',
        target_id: rescheduleModalEvent.id,
        snapshot_json: {
          meeting_id: rescheduleModalEvent.id,
          proposed_start_at: vals.proposed_start_at,
          proposed_end_at: vals.proposed_end_at,
          reason: vals.reason,
        },
      });
      setPendingActions((prev) => [act, ...prev]);
      setRescheduleModalEvent(null);
      message.success('已生成改期请求确认卡');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const isViewingSelf = targetUserId === user.id;

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      {/* Multi-person Common Slots Finder */}
      <Card
        className="fp-card"
        title={
          <Space>
            <ClockCircleOutlined style={{ color: '#1d4ed8' }} />
            <span>多人共同空档查询（工作日 09:00–12:00 / 13:00–18:00，15 分钟步长）</span>
          </Space>
        }
        extra={
          <Button
            type="primary"
            icon={<PlusOutlined />}
            data-testid="calendar-new-meeting-btn"
            onClick={() => {
              createForm.setFieldsValue({
                title: '项目周会',
                start_at: `${weekStart}T10:00:00+08:00`,
                end_at: `${weekStart}T11:00:00+08:00`,
                participant_ids: [user.id, 'E02'],
                location: '线上会议室',
              });
              setCreateModalOpen(true);
            }}
          >
            新建会议
          </Button>
        }
      >
        <Row gutter={12} align="bottom">
          <Col xs={24} md={8}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              参会人
            </Typography.Text>
            <Select
              mode="multiple"
              style={{ width: '100%', marginTop: 4 }}
              value={slotParticipants}
              onChange={setSlotParticipants}
              data-testid="slot-participants-select"
              options={directory.map((u) => ({
                value: u.id,
                label: `${u.id} ${u.display_name}`,
              }))}
            />
          </Col>
          <Col xs={12} md={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              开始日期
            </Typography.Text>
            <Input
              style={{ marginTop: 4 }}
              value={slotStartDate}
              onChange={(e) => setSlotStartDate(e.target.value)}
              data-testid="slot-start-date"
            />
          </Col>
          <Col xs={12} md={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              结束日期
            </Typography.Text>
            <Input
              style={{ marginTop: 4 }}
              value={slotEndDate}
              onChange={(e) => setSlotEndDate(e.target.value)}
              data-testid="slot-end-date"
            />
          </Col>
          <Col xs={12} md={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              时长 (15–180 分钟)
            </Typography.Text>
            <InputNumber
              min={15}
              max={180}
              step={15}
              style={{ width: '100%', marginTop: 4 }}
              value={slotDuration}
              onChange={(v) => setSlotDuration(v ?? 60)}
            />
          </Col>
          <Col xs={12} md={4}>
            <Button
              type="primary"
              icon={<SearchOutlined />}
              loading={findingSlots}
              block
              data-testid="find-common-slots-btn"
              onClick={() => void handleFindSlots()}
            >
              查找共同空档
            </Button>
          </Col>
        </Row>

        {foundSlots.length > 0 && (
          <List
            size="small"
            style={{ marginTop: 12 }}
            bordered
            data-testid="common-slots-list"
            dataSource={foundSlots}
            renderItem={(slot, idx) => (
              <List.Item
                actions={[
                  <Button
                    key="use"
                    type="link"
                    size="small"
                    data-testid={`use-slot-btn-${idx}`}
                    onClick={() => openCreateFromSlot(slot)}
                  >
                    选用此时段建会
                  </Button>,
                ]}
              >
                <Space>
                  <Tag color="blue">方案 {idx + 1}</Tag>
                  <span className="fp-mono">
                    {slot.start_at} ~ {slot.end_at}
                  </span>
                </Space>
              </List.Item>
            )}
          />
        )}
      </Card>

      {/* Pending Action Cards triggered from Calendar */}
      {pendingActions.length > 0 && (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          {pendingActions.map((act) => (
            <PendingActionCard
              key={act.id}
              action={act}
              onResolved={() => void loadEvents()}
            />
          ))}
        </Space>
      )}

      {/* Weekly Calendar View */}
      <Card
        className="fp-card"
        loading={loading}
        title={
          <Space wrap>
            <CalendarOutlined style={{ color: '#1d4ed8' }} />
            <span>周视图日程（{weekStart} ~ {weekEnd}）</span>
            <Tag color={isViewingSelf ? 'blue' : 'default'}>
              {isViewingSelf ? '本人日程（完整可见）' : `他人忙闲（可见性: ${visibility}）`}
            </Tag>
          </Space>
        }
        extra={
          <Space wrap>
            <Select
              style={{ width: 200 }}
              value={targetUserId}
              onChange={setTargetUserId}
              data-testid="calendar-user-select"
              options={directory.map((u) => ({
                value: u.id,
                label: u.id === user.id ? `${u.id} 本人` : `${u.id} ${u.display_name} (忙闲)`,
              }))}
            />
            <Button size="small" onClick={() => setWeekStart(addDaysIso(weekStart, -7))}>
              上一周
            </Button>
            <Button size="small" onClick={() => setWeekStart('2027-05-10')}>
              2027-05-10 周
            </Button>
            <Button size="small" onClick={() => setWeekStart('2027-05-18')}>
              2027-05-18 周
            </Button>
            <Button size="small" onClick={() => setWeekStart(addDaysIso(weekStart, 7))}>
              下一周
            </Button>
            <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadEvents()} />
          </Space>
        }
      >
        {!isViewingSelf && (
          <Alert
            type="info"
            showIcon
            message="隐私保护提示：查看同事日历时仅展示匿名忙闲块（不泄露会议标题、地点或组织者）。"
            style={{ marginBottom: 12 }}
          />
        )}

        <div className="fp-week-grid" data-testid="calendar-week-grid">
          {weekDates.map((d) => {
            const dayEvents = events.filter((ev) => {
              const sDate = toShanghaiDate(ev.start_at);
              const eDate = toShanghaiDate(ev.end_at);
              return d >= sDate && d <= eDate;
            });
            return (
              <div key={d} className="fp-day-col">
                <Typography.Text strong className="fp-num" style={{ display: 'block', marginBottom: 8 }}>
                  {d}
                </Typography.Text>
                {dayEvents.length === 0 ? (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    空闲
                  </Typography.Text>
                ) : (
                  dayEvents.map((ev, idx) => (
                    <div
                      key={`${ev.id ?? 'busy'}-${idx}`}
                      className={`fp-event-chip ${ev.event_type}`}
                    >
                      <div style={{ fontWeight: 600 }}>{ev.title}</div>
                      <div className="fp-mono" style={{ color: '#475569' }}>
                        {formatLocalTime(ev.start_at)} - {formatLocalTime(ev.end_at)}
                      </div>
                      {isViewingSelf && ev.event_type === 'meeting' && ev.id && (
                        <Space size={4} style={{ marginTop: 4 }} wrap>
                          {ev.organizer_id === user.id ? (
                            <>
                              <Button
                                size="small"
                                type="link"
                                style={{ padding: 0, height: 'auto', fontSize: 11 }}
                                onClick={() => {
                                  setMoveModalEvent(ev);
                                  moveForm.setFieldsValue({
                                    start_at: ev.start_at,
                                    end_at: ev.end_at,
                                  });
                                }}
                              >
                                改期
                              </Button>
                              <Button
                                size="small"
                                type="link"
                                danger
                                style={{ padding: 0, height: 'auto', fontSize: 11 }}
                                onClick={() => void handleCancelMeetingAction(ev)}
                              >
                                取消
                              </Button>
                            </>
                          ) : (
                            <Button
                              size="small"
                              type="link"
                              style={{ padding: 0, height: 'auto', fontSize: 11 }}
                              onClick={() => {
                                setRescheduleModalEvent(ev);
                                rescheduleForm.setFieldsValue({
                                  proposed_start_at: ev.start_at,
                                  proposed_end_at: ev.end_at,
                                  reason: '时间冲突申请改期',
                                });
                              }}
                            >
                              申请改期
                            </Button>
                          )}
                        </Space>
                      )}
                    </div>
                  ))
                )}
              </div>
            );
          })}
        </div>
      </Card>

      {/* Create Meeting Modal */}
      <Modal
        title="新建会议（生成待确认卡片）"
        open={createModalOpen}
        onCancel={() => setCreateModalOpen(false)}
        onOk={() => createForm.submit()}
        okText="生成确认卡"
      >
        <Form form={createForm} layout="vertical" onFinish={handleCreateMeetingAction}>
          <Form.Item name="title" label="会议主题" rules={[{ required: true }]}>
            <Input data-testid="create-meeting-title" />
          </Form.Item>
          <Form.Item name="start_at" label="开始时间 (ISO +08:00)" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="end_at" label="结束时间 (ISO +08:00)" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="participant_ids" label="参会人" rules={[{ required: true }]}>
            <Select
              mode="multiple"
              options={directory.map((u) => ({
                value: u.id,
                label: `${u.id} ${u.display_name}`,
              }))}
            />
          </Form.Item>
          <Form.Item name="location" label="地点">
            <Input />
          </Form.Item>
        </Form>
      </Modal>

      {/* Move Meeting Modal */}
      <Modal
        title={`改期自有会议：${moveModalEvent?.title ?? ''}`}
        open={Boolean(moveModalEvent)}
        onCancel={() => setMoveModalEvent(null)}
        onOk={() => moveForm.submit()}
        okText="生成改期确认卡"
      >
        <Form form={moveForm} layout="vertical" onFinish={handleMoveMeetingAction}>
          <Form.Item name="start_at" label="新开始时间 (ISO +08:00)" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="end_at" label="新结束时间 (ISO +08:00)" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
        </Form>
      </Modal>

      {/* Reschedule Request Modal */}
      <Modal
        title={`申请改期：${rescheduleModalEvent?.title ?? ''}`}
        open={Boolean(rescheduleModalEvent)}
        onCancel={() => setRescheduleModalEvent(null)}
        onOk={() => rescheduleForm.submit()}
        okText="生成改期请求确认卡"
      >
        <Form form={rescheduleForm} layout="vertical" onFinish={handleRescheduleReqAction}>
          <Form.Item
            name="proposed_start_at"
            label="建议新开始时间 (ISO +08:00)"
            rules={[{ required: true }]}
          >
            <Input />
          </Form.Item>
          <Form.Item
            name="proposed_end_at"
            label="建议新结束时间 (ISO +08:00)"
            rules={[{ required: true }]}
          >
            <Input />
          </Form.Item>
          <Form.Item name="reason" label="改期原因" rules={[{ required: true }]}>
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  );
}
