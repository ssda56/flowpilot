import { workbenchDates } from '../../workbenchDefaults';
import { useRef, useState } from 'react';
import { Alert, Button, Col, Divider, Drawer, Form, Input, InputNumber, Row, Select, Space, Tabs, message } from 'antd';
import { EditOutlined, SaveOutlined } from '@ant-design/icons';
import { ApiError, createDraft, createPendingAction, patchDraft, previewTrip } from '../../api/client';
import type { DraftItem, PendingActionItem, TripPreviewResponse, DirectoryUser } from '../../types';

interface TripFields {
  start_date: string;
  end_date: string;
  departure_city: string;
  destination_city: string;
  hotel_nights?: number;
  hotel_unit_price?: number;
  ticket_cost?: number;
  budget_limit?: number;
  reason: string;
}

function tripCosts(vals: TripFields) {
  return {
    start_date: vals.start_date,
    end_date: vals.end_date,
    departure_city: vals.departure_city,
    destination_city: vals.destination_city,
    hotel_nights: vals.hotel_nights ?? undefined,
    hotel_unit_price: String(vals.hotel_unit_price ?? 0),
    budget_limit: vals.budget_limit == null ? undefined : String(vals.budget_limit),
    cost_items: [{ name: '往返交通', amount: String(vals.ticket_cost ?? 0) }],
  };
}

interface Props {
  demo: boolean;
  manualOpen: boolean;
  directory: DirectoryUser[];
  participants: string[];
  onClose: () => void;
  onCreated: (action: PendingActionItem) => void;
}

export default function ManualFormDrawer({ demo, manualOpen, directory, participants, onClose, onCreated }: Props) {
  const dates = workbenchDates(demo);
  const [saving, setSaving] = useState(false);
  async function submit(action: () => Promise<void>) {
    if (saving) return;
    setSaving(true);
    try { await action(); } finally { setSaving(false); }
  }
  const [activeDraft, setActiveDraft] = useState<DraftItem | null>(null);
  const [tripPreview, setTripPreview] = useState<TripPreviewResponse | null>(null);
  const [leaveForm] = Form.useForm();
  const [tripForm] = Form.useForm();
  const [meetingForm] = Form.useForm();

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
      onCreated(act);
      message.success('已生成年假确认卡，请核对后点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const previewVersion = useRef(0);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewStale, setPreviewStale] = useState(false);
  const invalidatePreview = () => {
    previewVersion.current++;
    if (tripPreview || previewLoading) setPreviewStale(true);
    setTripPreview(null);
    setPreviewLoading(false);
  };

  const handleTripPreview = async () => {
    const version = ++previewVersion.current;
    setTripPreview(null);
    setPreviewLoading(true);
    try {
      const vals = await tripForm.validateFields([
        'start_date', 'end_date', 'departure_city', 'destination_city',
        'hotel_nights', 'hotel_unit_price', 'ticket_cost', 'budget_limit',
      ]);
      if (version !== previewVersion.current) return;
      const res = await previewTrip(tripCosts(vals));
      if (version !== previewVersion.current) return;
      setPreviewStale(false);
      setTripPreview(res);
    } catch (err) {
      if (version === previewVersion.current && err instanceof Error) {
        message.error(err instanceof ApiError ? err.detail : err.message);
      }
    } finally {
      if (version === previewVersion.current) setPreviewLoading(false);
    }
  };

  const handleManualTripSubmit = async (vals: TripFields) => {
    try {
      const act = await createPendingAction({
        action_type: 'trip.submit',
        snapshot_json: { ...tripCosts(vals), reason: vals.reason },
      });
      onCreated(act);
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
      onCreated(act);
      message.success('已生成创建会议确认卡，请核对后点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  return (
    <Drawer
      title="手动填写与草案"
      width={640}
      open={manualOpen}
      onClose={onClose}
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
                  start_date: dates.leave,
                  end_date: dates.leaveEnd,
                  reason: demo ? '家庭休假' : '',
                }}
                onFinish={values => void submit(() => handleManualLeaveSubmit(values))}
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
                    loading={saving} icon={<SaveOutlined />}
                    onClick={() => void submit(() => handleSaveDraft('leave', leaveForm.getFieldsValue()))}
                  >
                    保存草案
                  </Button>
                  <Button type="primary" loading={saving} htmlType="submit" data-testid="manual-leave-submit">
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
                onValuesChange={invalidatePreview}
                layout="vertical"
                initialValues={{
                  start_date: dates.trip,
                  end_date: dates.tripEnd,
                  ...(demo ? {
                    departure_city: '北京',
                    destination_city: '上海',
                    hotel_nights: 2,
                    hotel_unit_price: 550,
                    ticket_cost: 1100,
                    budget_limit: 4000,
                    reason: '上海客户方案评审',
                  } : { hotel_nights: 2 }),
                }}
                onFinish={values => void submit(() => handleManualTripSubmit(values))}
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
                  <Button onClick={() => void handleTripPreview()} loading={previewLoading} data-testid="trip-preview-btn">
                    费用与冲突试算
                  </Button>
                  <Button
                    loading={saving} icon={<SaveOutlined />}
                    onClick={() => void submit(() => handleSaveDraft('trip', tripForm.getFieldsValue()))}
                  >
                    保存草案
                  </Button>
                  <Button type="primary" loading={saving} htmlType="submit" data-testid="manual-trip-submit">
                    生成差旅确认卡
                  </Button>
                </Space>

                {previewStale && !previewLoading && (
                  <Alert type="warning" showIcon message="差旅信息已修改，请重新试算费用与冲突" />
                )}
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
                  start_at: dates.meeting + 'T10:00:00+08:00',
                  end_at: dates.meeting + 'T11:00:00+08:00',
                  participant_ids: participants,
                  location: '线上会议室',
                }}
                onFinish={values => void submit(() => handleManualMeetingSubmit(values))}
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
                    options={directory.map(person => ({
                      value: person.id,
                      label: person.id + ' ' + person.display_name,
                    }))}
                  />
                </Form.Item>
                <Form.Item name="location" label="地点">
                  <Input />
                </Form.Item>
                <Button type="primary" loading={saving} htmlType="submit" data-testid="manual-meeting-submit">
                  生成会议确认卡
                </Button>
              </Form>
            ),
          },
        ]}
      />
    </Drawer>
  );
}
