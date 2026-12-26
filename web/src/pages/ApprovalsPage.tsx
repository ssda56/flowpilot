import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Drawer,
  Empty,
  Input,
  Modal,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  CheckOutlined,
  CheckSquareOutlined,
  CloseOutlined,
  ReloadOutlined,
  ToolOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  createPendingAction,
  fetchInbox,
  recoverBlockedRequest,
  terminateBlockedRequest,
} from '../api/client';
import { PendingActionCard } from '../components/PendingActionCard';
import type {
  InboxResponse,
  OARequestItem,
  PendingActionItem,
  RescheduleRequestItem,
  UserProfile,
} from '../types';

interface ApprovalsPageProps {
  user: UserProfile;
}

export function ApprovalsPage({ user }: ApprovalsPageProps) {
  const [preview, setPreview] = useState<OARequestItem | null>(null);
  const [inbox, setInbox] = useState<InboxResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [stagedActions, setStagedActions] = useState<PendingActionItem[]>([]);

  // Reject comment modal (comment is required for rejection)
  const [rejectTarget, setRejectTarget] = useState<OARequestItem | null>(null);
  const [rejectComment, setRejectComment] = useState('');

  const loadInbox = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchInbox();
      setInbox(data);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadInbox();
  }, [loadInbox]);

  const handleStageApprove = async (req: OARequestItem) => {
    try {
      const act = await createPendingAction({
        action_type: 'approval.approve',
        target_type: 'request',
        target_id: req.id,
        expected_version: req.version,
        snapshot_json: {
          request_id: req.id,
          employee_id: req.employee_id,
          request_type: req.request_type,
          start_date: req.start_date,
          end_date: req.end_date,
          comment: '同意',
        },
      });
      setStagedActions((prev) => [act, ...prev]);
      message.info('已生成审批通过确认卡，请点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleConfirmRejectStage = async () => {
    if (!rejectTarget) return;
    if (!rejectComment.trim()) {
      message.warning('驳回申请必须填写审批意见');
      return;
    }
    try {
      const act = await createPendingAction({
        action_type: 'approval.reject',
        target_type: 'request',
        target_id: rejectTarget.id,
        expected_version: rejectTarget.version,
        snapshot_json: {
          request_id: rejectTarget.id,
          employee_id: rejectTarget.employee_id,
          request_type: rejectTarget.request_type,
          comment: rejectComment.trim(),
        },
      });
      setStagedActions((prev) => [act, ...prev]);
      setRejectTarget(null);
      setRejectComment('');
      message.info('已生成审批驳回确认卡，请点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleStageRescheduleDecision = async (
    rr: RescheduleRequestItem,
    decision: 'accept' | 'reject',
  ) => {
    try {
      const act = await createPendingAction({
        action_type: decision === 'accept' ? 'reschedule.accept' : 'reschedule.reject',
        target_type: 'reschedule_request',
        target_id: rr.id,
        expected_version: rr.version,
        snapshot_json: {
          reschedule_request_id: rr.id,
          meeting_id: rr.meeting_id,
          proposed_start_at: rr.proposed_start_at,
          proposed_end_at: rr.proposed_end_at,
        },
      });
      setStagedActions((prev) => [act, ...prev]);
      message.info('已生成改期处理确认卡，请点击确认执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleRecoverBlocked = async (reqId: string) => {
    try {
      await recoverBlockedRequest(reqId);
      message.success(`单据 ${reqId} 已恢复正常审批流`);
      void loadInbox();
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleTerminateBlocked = async (reqId: string) => {
    try {
      await terminateBlockedRequest(reqId, 'HR/维护人员终止阻塞单据');
      message.success(`单据 ${reqId} 已维护终止`);
      void loadInbox();
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const pendingApprovals = inbox?.pending_approvals ?? [];
  const blockedRequests = inbox?.blocked_requests ?? [];
  const pendingReschedules = inbox?.pending_reschedule_requests ?? [];
  const serverPendingActions = inbox?.pending_actions ?? [];

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Drawer title="待办详情" open={!!preview} width={430} onClose={() => setPreview(null)}>
        {preview && <div className="fp-review">
          <h2>{preview.employee_name ?? preview.employee_id} · {preview.request_type === 'trip' ? '差旅' : '年假'}</h2>
          <p>{preview.start_date} 至 {preview.end_date}</p>
          <p>{preview.reason || '无补充说明'}</p>
          {preview.request_type === 'trip' && <p>{preview.departure_city} → {preview.destination_city} · ¥{preview.estimated_cost}</p>}
          <small>{preview.id}</small>
          <div className="fp-review-actions">
            <Button type="primary" onClick={() => {
              setPreview(null);
              void handleStageApprove(preview);
            }}>同意</Button>
            <Button danger onClick={() => {
              setPreview(null);
              setRejectTarget(preview);
              setRejectComment('');
            }}>驳回</Button>
          </div>
        </div>}
      </Drawer>
      {stagedActions.length > 0 && (
        <Card className="fp-card" size="small" title="待你确认">
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            {stagedActions.map((act) => (
              <PendingActionCard
                key={act.id}
                action={act}
                onResolved={() => void loadInbox()}
              />
            ))}
          </Space>
        </Card>
      )}

      <Card
        className="fp-card"
        title={
          <Space>
            <CheckSquareOutlined style={{ color: '#1d4ed8' }} />
            <span>{user.display_name} 的待办</span>
          </Space>
        }
        extra={
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadInbox()}>
            刷新待办
          </Button>
        }
      >
        <Alert
          type="info"
          showIcon
          message="同意或驳回后，请核对并确认操作。提交前可取消。"
          style={{ marginBottom: 16 }}
        />

        <Tabs
          items={[
            {
              key: 'approvals',
              label: `待我审批 (${pendingApprovals.length})`,
              children:
                pendingApprovals.length === 0 ? (
                  <Empty description="当前身份下暂无待审批单据" />
                ) : (
                  <Table<OARequestItem> scroll={{x: 830}}
                    rowKey="id"
                    className="fp-approval-list"
                    dataSource={pendingApprovals}
                    pagination={false}
                    data-testid="approvals-table"
                    columns={[
                      {
                        title: '单号',
                        dataIndex: 'id',
                        render: (v: string) => <span className="fp-mono">{v}</span>,
                      },
                      {
                        title: '申请人',
                        render: (_, r) => <Button type="link" style={{padding:0}} onClick={() => setPreview(r)}>{r.employee_name ?? r.employee_id} ({r.department_id})</Button>,
                      },
                      {
                        title: '类型',
                        dataIndex: 'request_type',
                        render: (v: string) => (
                          <Tag color={v === 'leave' ? 'blue' : 'cyan'}>
                            {v === 'leave' ? '年假' : '差旅'}
                          </Tag>
                        ),
                      },
                      {
                        title: '日期 / 费用',
                        render: (_, r) => (
                          <span className="fp-num">
                            {r.start_date} ~ {r.end_date}
                            {r.request_type === 'trip' ? ` · ¥${r.estimated_cost}` : ''}
                          </span>
                        ),
                      },
                      { title: '事由', dataIndex: 'reason' },
                      {
                        title: '当前节点',
                        dataIndex: 'status',
                        render: (v: string) => (
                          <Tag color="processing">
                            {v === 'pending_manager' ? '一级主管审批' : '二级 HR 审批'}
                          </Tag>
                        ),
                      },
                      {
                        title: '操作',
                        render: (_, r) => (
                          <Space>
                            <Button
                              size="small"
                              type="primary"
                              icon={<CheckOutlined />}
                              data-testid={`approve-btn-${r.id}`}
                              onClick={() => void handleStageApprove(r)}
                            >
                              同意
                            </Button>
                            <Button
                              size="small"
                              danger
                              icon={<CloseOutlined />}
                              data-testid={`reject-btn-${r.id}`}
                              onClick={() => {
                                setRejectTarget(r);
                                setRejectComment('');
                              }}
                            >
                              驳回
                            </Button>
                          </Space>
                        ),
                      },
                    ]}
                  />
                ),
            },
            {
              key: 'blocked',
              label: `阻塞单据 (${blockedRequests.length})`,
              children:
                blockedRequests.length === 0 ? (
                  <Empty description="当前无阻塞单据" />
                ) : (
                  <Table<OARequestItem> scroll={{x: 830}}
                    rowKey="id"
                    dataSource={blockedRequests}
                    pagination={false}
                    columns={[
                      {
                        title: '单号',
                        dataIndex: 'id',
                        render: (v: string) => <span className="fp-mono">{v}</span>,
                      },
                      { title: '申请人', dataIndex: 'employee_id' },
                      {
                        title: '阻塞原因',
                        dataIndex: 'blocked_reason',
                        render: (v: string | null) => <Tag color="error">{v ?? 'unknown'}</Tag>,
                      },
                      { title: '阻塞详情', dataIndex: 'blocked_detail' },
                      {
                        title: '维护操作',
                        render: (_, r) => (
                          <Space>
                            <Button
                              size="small"
                              icon={<ToolOutlined />}
                              onClick={() => void handleRecoverBlocked(r.id)}
                            >
                              尝试恢复
                            </Button>
                            <Button
                              size="small"
                              danger
                              onClick={() => void handleTerminateBlocked(r.id)}
                            >
                              维护终止
                            </Button>
                          </Space>
                        ),
                      },
                    ]}
                  />
                ),
            },
            {
              key: 'reschedules',
              label: `待处理改期请求 (${pendingReschedules.length})`,
              children:
                pendingReschedules.length === 0 ? (
                  <Empty description="暂无待处理会议改期请求" />
                ) : (
                  <Table<RescheduleRequestItem> scroll={{x: 830}}
                    rowKey="id"
                    dataSource={pendingReschedules}
                    pagination={false}
                    columns={[
                      {
                        title: '请求 ID',
                        dataIndex: 'id',
                        render: (v: string) => <span className="fp-mono">{v}</span>,
                      },
                      {
                        title: '会议 ID',
                        dataIndex: 'meeting_id',
                        render: (v: string) => <span className="fp-mono">{v}</span>,
                      },
                      { title: '发起人', dataIndex: 'requester_id' },
                      {
                        title: '建议新时段',
                        render: (_, r) => (
                          <span className="fp-mono">
                            {r.proposed_start_at} ~ {r.proposed_end_at}
                          </span>
                        ),
                      },
                      { title: '原因', dataIndex: 'reason' },
                      {
                        title: '操作',
                        render: (_, r) => (
                          <Space>
                            <Button
                              size="small"
                              type="primary"
                              onClick={() => void handleStageRescheduleDecision(r, 'accept')}
                            >
                              接受
                            </Button>
                            <Button
                              size="small"
                              danger
                              onClick={() => void handleStageRescheduleDecision(r, 'reject')}
                            >
                              拒绝
                            </Button>
                          </Space>
                        ),
                      },
                    ]}
                  />
                ),
            },
            {
              key: 'actions',
              label: `未决确认卡 (${serverPendingActions.length})`,
              children:
                serverPendingActions.length === 0 ? (
                  <Empty description="当前无未决确认卡" />
                ) : (
                  <Space direction="vertical" size={12} style={{ width: '100%' }}>
                    {serverPendingActions.map((act) => (
                      <PendingActionCard
                        key={act.id}
                        action={act}
                        onResolved={() => void loadInbox()}
                      />
                    ))}
                  </Space>
                ),
            },
          ]}
        />
      </Card>

      {/* Reject Comment Modal */}
      <Modal
        title={`驳回申请单 ${rejectTarget?.id ?? ''}（必填审批意见）`}
        open={Boolean(rejectTarget)}
        onCancel={() => setRejectTarget(null)}
        onOk={() => void handleConfirmRejectStage()}
        okText="生成驳回确认卡"
        okButtonProps={{ danger: true }}
      >
        <Typography.Paragraph type="secondary">
          根据审批规范，驳回申请必须填写明确意见。
        </Typography.Paragraph>
        <Input.TextArea
          rows={3}
          value={rejectComment}
          onChange={(e) => setRejectComment(e.target.value)}
          placeholder="请输入驳回原因（必填）..."
          data-testid="reject-comment-input"
        />
      </Modal>
    </Space>
  );
}
