import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Progress,
  Row,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Timeline,
  Typography,
  message,
} from 'antd';
import {
  CalendarOutlined,
  EyeOutlined,
  ReloadOutlined,
  RollbackOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  createPendingAction,
  fetchLeaveBalance,
  fetchMyRequests,
  fetchRequestDetail,
} from '../api/client';
import { PendingActionCard } from '../components/PendingActionCard';
import type { LeaveBalance, OARequestItem, PendingActionItem, UserProfile } from '../types';

const STATUS_TAG: Record<string, { label: string; color: string }> = {
  pending_manager: { label: '待主管审批', color: 'processing' },
  pending_hr: { label: '待 HR 审批', color: 'geekblue' },
  approved: { label: '已通过', color: 'success' },
  rejected: { label: '已驳回', color: 'error' },
  withdrawn: { label: '已撤回', color: 'default' },
  terminated: { label: '已终止', color: 'volcano' },
};

interface RequestsPageProps {
  user: UserProfile;
}

export function RequestsPage({ user }: RequestsPageProps) {
  const [balance, setBalance] = useState<LeaveBalance | null>(null);
  const [requests, setRequests] = useState<OARequestItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<'all' | 'leave' | 'trip'>('all');
  const [selectedDetail, setSelectedDetail] = useState<OARequestItem | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [withdrawAction, setWithdrawAction] = useState<PendingActionItem | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [bal, reqRes] = await Promise.all([
        fetchLeaveBalance(2027).catch(() => null),
        fetchMyRequests(),
      ]);
      setBalance(bal);
      setRequests(reqRes.items);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const openDetail = async (id: string) => {
    setWithdrawAction(null);
    try {
      const detail = await fetchRequestDetail(id);
      setSelectedDetail(detail);
      setDetailOpen(true);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const handleCreateWithdrawAction = async (req: OARequestItem) => {
    try {
      const act = await createPendingAction({
        action_type: 'request.withdraw',
        target_type: 'request',
        target_id: req.id,
        expected_version: req.version,
        snapshot_json: {
          request_id: req.id,
          request_type: req.request_type,
          start_date: req.start_date,
          end_date: req.end_date,
        },
      });
      setWithdrawAction(act);
      message.info('已生成撤回确认卡，请确认后执行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    }
  };

  const filtered =
    activeTab === 'all'
      ? requests
      : requests.filter((r) => r.request_type === activeTab);

  const usedPercent =
    balance && balance.total_days > 0
      ? Math.round(((balance.used_days + balance.pending_days) / balance.total_days) * 100)
      : 0;

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      {/* Annual Leave Balance Overview */}
      <Card
        className="fp-card"
        title={
          <Space>
            <CalendarOutlined style={{ color: '#1d4ed8' }} />
            <span>2027 年度年假余额（{user.display_name}）</span>
          </Space>
        }
        extra={
          <Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>
            刷新
          </Button>
        }
      >
        {balance ? (
          <Row gutter={16} align="middle" data-testid="leave-balance-panel">
            <Col xs={12} sm={5}>
              <Statistic title="年度总额 (天)" value={balance.total_days} className="fp-num" />
            </Col>
            <Col xs={12} sm={5}>
              <Statistic
                title="审批中预占 (天)"
                value={balance.pending_days}
                valueStyle={{ color: '#d97706' }}
                className="fp-num"
              />
            </Col>
            <Col xs={12} sm={5}>
              <Statistic
                title="已使用 (天)"
                value={balance.used_days}
                valueStyle={{ color: '#475569' }}
                className="fp-num"
              />
            </Col>
            <Col xs={12} sm={5}>
              <Statistic
                title="当前可用 (天)"
                value={balance.remaining_days}
                valueStyle={{ color: '#16a34a', fontWeight: 700 }}
                className="fp-num"
              />
            </Col>
            <Col xs={24} sm={4}>
              <Progress
                percent={usedPercent}
                status={usedPercent >= 90 ? 'exception' : 'active'}
                format={(p) => `占用 ${p}%`}
              />
            </Col>
          </Row>
        ) : (
          <Empty description="暂无 2027 年假余额记录" />
        )}
      </Card>

      {/* Requests Table */}
      <Card className="fp-card" title="我的申请记录（年假与差旅）">
        <Tabs
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as 'all' | 'leave' | 'trip')}
          items={[
            { key: 'all', label: `全部 (${requests.length})` },
            {
              key: 'leave',
              label: `年假申请 (${requests.filter((r) => r.request_type === 'leave').length})`,
            },
            {
              key: 'trip',
              label: `差旅申请 (${requests.filter((r) => r.request_type === 'trip').length})`,
            },
          ]}
        />

        <Table<OARequestItem>
          rowKey="id"
          loading={loading}
          dataSource={filtered}
          pagination={{ pageSize: 10 }}
          data-testid="requests-table"
          columns={[
            {
              title: '申请单号',
              dataIndex: 'id',
              render: (v: string) => <span className="fp-mono">{v}</span>,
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
              title: '起止日期',
              render: (_, r) => (
                <span className="fp-num">
                  {r.start_date} ~ {r.end_date}
                  {r.workdays !== null ? ` (${r.workdays}工作日)` : ''}
                </span>
              ),
            },
            {
              title: '行程 / 事由',
              render: (_, r) =>
                r.request_type === 'trip'
                  ? `${r.departure_city ?? ''} → ${r.destination_city ?? ''}｜${r.reason}`
                  : r.reason,
            },
            {
              title: '预估费用 / 预算',
              render: (_, r) =>
                r.request_type === 'trip' ? (
                  <span className="fp-num">
                    ¥{r.estimated_cost}
                    {r.budget_limit ? ` / 上限 ¥${r.budget_limit}` : ''}
                  </span>
                ) : (
                  '—'
                ),
            },
            {
              title: '状态',
              render: (_, r) => {
                const st = STATUS_TAG[r.status] ?? { label: r.status, color: 'default' };
                return (
                  <Space size={4}>
                    <Tag color={st.color}>{st.label}</Tag>
                    {r.processing_status === 'blocked' && (
                      <Tag color="error">阻塞: {r.blocked_reason}</Tag>
                    )}
                  </Space>
                );
              },
            },
            {
              title: '操作',
              render: (_, r) => (
                <Button
                  size="small"
                  icon={<EyeOutlined />}
                  data-testid={`view-request-${r.id}`}
                  onClick={() => void openDetail(r.id)}
                >
                  详情与时间线
                </Button>
              ),
            },
          ]}
        />
      </Card>

      {/* Request Detail & Approval Timeline Drawer */}
      <Drawer
        title={selectedDetail ? `申请详情 · ${selectedDetail.id}` : '申请详情'}
        width={620}
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
      >
        {selectedDetail && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            {selectedDetail.processing_status === 'blocked' && (
              <Alert
                type="error"
                showIcon
                message={`审批流程阻塞：${selectedDetail.blocked_reason}`}
                description={selectedDetail.blocked_detail}
              />
            )}

            <Descriptions bordered column={2} size="small">
              <Descriptions.Item label="类型">
                {selectedDetail.request_type === 'leave' ? '年假' : '差旅'}
              </Descriptions.Item>
              <Descriptions.Item label="状态">
                <Tag color={STATUS_TAG[selectedDetail.status]?.color ?? 'default'}>
                  {STATUS_TAG[selectedDetail.status]?.label ?? selectedDetail.status}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="日期">
                {selectedDetail.start_date} ~ {selectedDetail.end_date}
              </Descriptions.Item>
              <Descriptions.Item label="工作日数">
                {selectedDetail.workdays ?? '—'}
              </Descriptions.Item>
              {selectedDetail.request_type === 'trip' && (
                <>
                  <Descriptions.Item label="出发 → 目的">
                    {selectedDetail.departure_city} → {selectedDetail.destination_city}
                  </Descriptions.Item>
                  <Descriptions.Item label="预估总费用 (CNY)">
                    ¥{selectedDetail.estimated_cost}
                    {selectedDetail.budget_limit
                      ? `（预算上限 ¥${selectedDetail.budget_limit}）`
                      : ''}
                  </Descriptions.Item>
                </>
              )}
              <Descriptions.Item label="事由" span={2}>
                {selectedDetail.reason}
              </Descriptions.Item>
              <Descriptions.Item label="制度版本">
                <span className="fp-mono">{selectedDetail.policy_version ?? '—'}</span>
              </Descriptions.Item>
              <Descriptions.Item label="数据版本">v{selectedDetail.version}</Descriptions.Item>
            </Descriptions>

            <Card size="small" title="审批时间线">
              {selectedDetail.approvals && selectedDetail.approvals.length > 0 ? (
                <Timeline
                  items={selectedDetail.approvals.map((step) => ({
                    color:
                      step.decision === 'approved'
                        ? 'green'
                        : step.decision === 'rejected'
                          ? 'red'
                          : 'blue',
                    children: (
                      <Space direction="vertical" size={2}>
                        <Typography.Text strong>
                          第 {step.step_order} 级（{step.approver_role}）· 审批人：
                          {step.approver_id ?? '待分配'}
                        </Typography.Text>
                        <Space>
                          <Tag>{step.decision}</Tag>
                          {step.decided_at && (
                            <Typography.Text type="secondary" className="fp-mono">
                              {step.decided_at}
                            </Typography.Text>
                          )}
                        </Space>
                        {step.comment && (
                          <Typography.Text type="secondary">意见：{step.comment}</Typography.Text>
                        )}
                      </Space>
                    ),
                  }))}
                />
              ) : (
                <Typography.Text type="secondary">暂无审批步骤记录</Typography.Text>
              )}
            </Card>

            {(selectedDetail.status === 'pending_manager' ||
              selectedDetail.status === 'pending_hr') && (
              <Button
                danger
                icon={<RollbackOutlined />}
                data-testid="request-withdraw-btn"
                onClick={() => void handleCreateWithdrawAction(selectedDetail)}
              >
                发起撤回申请（生成确认卡）
              </Button>
            )}

            {withdrawAction && (
              <PendingActionCard
                action={withdrawAction}
                summary={`撤回申请 ${selectedDetail.id}`}
                onResolved={() => {
                  void loadData();
                  void openDetail(selectedDetail.id);
                }}
              />
            )}
          </Space>
        )}
      </Drawer>
    </Space>
  );
}
