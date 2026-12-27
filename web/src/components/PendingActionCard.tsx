import { useEffect, useState } from 'react';
import { Alert, Button, Card, Descriptions, Space, Tag, Typography, message } from 'antd';
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  generateIdempotencyKey,
  resolvePendingAction,
} from '../api/client';
import type { PendingActionItem } from '../types';

const ACTION_LABELS: Record<string, { title: string; color: string }> = {
  'leave.submit': { title: '提交年假申请', color: 'blue' },
  'trip.submit': { title: '提交差旅申请', color: 'cyan' },
  'request.withdraw': { title: '撤回申请单', color: 'orange' },
  'approval.approve': { title: '审批通过', color: 'green' },
  'approval.reject': { title: '审批驳回', color: 'red' },
  'meeting.create': { title: '创建会议', color: 'geekblue' },
  'meeting.move': { title: '改期自有会议', color: 'purple' },
  'meeting.cancel': { title: '取消会议', color: 'volcano' },
  'reschedule.request': { title: '发起会议改期请求', color: 'gold' },
  'reschedule.accept': { title: '接受改期请求', color: 'green' },
  'reschedule.reject': { title: '拒绝改期请求', color: 'red' },
};

const FIELD_LABELS: Record<string, string> = {
  start_date: '开始日期',
  end_date: '结束日期',
  reason: '事由',
  departure_city: '出发城市',
  destination_city: '目的城市',
  hotel_nights: '住宿晚数',
  hotel_unit_price: '每晚住宿单价 (CNY)',
  budget_limit: '预算上限 (CNY)',
  commute_minutes: '市内通勤 (分钟)',
  cost_items: '费用明细',
  title: '会议主题',
  start_at: '会议开始时间',
  end_at: '会议结束时间',
  location: '会议地点',
  participant_ids: '参会人员',
  meeting_id: '目标会议 ID',
  proposed_start_at: '建议新开始时间',
  proposed_end_at: '建议新结束时间',
  request_id: '目标申请单 ID',
  comment: '审批意见',
  reschedule_request_id: '改期请求 ID',
};

function formatSnapshotVal(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—';
  if (Array.isArray(val)) {
    if (val.length === 0) return '—';
    return val
      .map((item) => {
        if (typeof item === 'object' && item !== null) {
          const obj = item as Record<string, unknown>;
          if ('name' in obj && 'amount' in obj) {
            return `${obj.name}: ¥${obj.amount}`;
          }
          return JSON.stringify(obj);
        }
        return String(item);
      })
      .join('，');
  }
  if (typeof val === 'object') {
    return JSON.stringify(val);
  }
  return String(val);
}

interface PendingActionCardProps {
  action: PendingActionItem;
  summary?: string;
  onResolved?: (actionId: string, decision: 'confirm' | 'reject', result: Record<string, unknown>) => void;
}

export function PendingActionCard({ action, summary, onResolved }: PendingActionCardProps) {
  const [status, setStatus] = useState(action.status);
  const [result, setResult] = useState<Record<string, unknown> | null>(action.result_json);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [loading, setLoading] = useState<'confirm' | 'reject' | null>(null);
  const [remainingSec, setRemainingSec] = useState<number>(() => {
    const diff = Math.floor((new Date(action.expires_at).getTime() - Date.now()) / 1000);
    return Math.max(0, diff);
  });

  useEffect(() => {
    setStatus(action.status);
    setResult(action.result_json);
  }, [action.status, action.result_json]);

  useEffect(() => {
    if (status !== 'pending') return;
    const timer = window.setInterval(() => {
      const diff = Math.floor((new Date(action.expires_at).getTime() - Date.now()) / 1000);
      setRemainingSec(Math.max(0, diff));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [action.expires_at, status]);

  const meta = ACTION_LABELS[action.action_type] ?? {
    title: action.action_type,
    color: 'default',
  };

  const handleResolve = async (decision: 'confirm' | 'reject') => {
    setLoading(decision);
    setErrorText(null);
    try {
      const idemKey = generateIdempotencyKey();
      const res = await resolvePendingAction(action.id, decision, idemKey);
      const nextStatus = decision === 'confirm' ? 'confirmed' : 'rejected';
      setStatus(nextStatus);
      setResult(res);
      message.success(decision === 'confirm' ? `${meta.title}已确认执行` : `${meta.title}已取消`);
      onResolved?.(action.id, decision, res);
    } catch (err) {
      const detail = err instanceof ApiError ? `[${err.status}] ${err.detail}` : String(err);
      setErrorText(detail);
      message.error(detail);
    } finally {
      setLoading(null);
    }
  };

  const minutes = Math.floor(remainingSec / 60);
  const seconds = remainingSec % 60;
  const isPending = status === 'pending';

  const cardClass =
    status === 'confirmed'
      ? 'fp-action-card resolved'
      : status === 'rejected'
        ? 'fp-action-card rejected'
        : 'fp-action-card';

  const snapEntries = Object.entries(action.snapshot_json ?? {}).filter(
    ([, v]) => v !== null && v !== undefined && v !== '',
  );

  return (
    <Card
      size="small"
      className={cardClass}
      data-testid={`action-card-${action.id}`}
      data-action-type={action.action_type}
      title={
        <Space wrap>
          <SafetyCertificateOutlined style={{ color: '#2563eb' }} />
          <strong>{meta.title}</strong>
          <details className="fp-details"><summary>编号与版本</summary>
          <Typography.Text className="fp-mono" type="secondary">
            {action.id}
          </Typography.Text>
          {action.target_id && (
            <Tag className="fp-mono">
              对象: {action.target_type ?? 'resource'}/{action.target_id}
              {action.expected_version !== null ? ` v${action.expected_version}` : ''}
            </Tag>
          )}
          </details>
        </Space>
      }
      extra={
        <Space>
          {isPending ? (
            <Tag icon={<ClockCircleOutlined />} color={remainingSec < 90 ? 'error' : 'processing'}>
              {remainingSec > 0 ? '有效期 ' + minutes + ':' + String(seconds).padStart(2, '0') : '请核对有效期'}
            </Tag>
          ) : status === 'confirmed' ? (
            <Tag icon={<CheckCircleOutlined />} color="success">
              已确认执行
            </Tag>
          ) : (
            <Tag icon={<CloseCircleOutlined />} color="default">
              {status === 'rejected' ? '已取消' : status}
            </Tag>
          )}
        </Space>
      }
    >
      {summary && (
        <Typography.Paragraph style={{ marginBottom: 10, fontWeight: 500 }}>
          {summary}
        </Typography.Paragraph>
      )}

      <details open={isPending} className="fp-action-details">
        <summary>{isPending ? '核对操作信息' : '查看操作信息'}</summary>
      <Descriptions size="small" column={{xs:1,sm:2}} bordered style={{ marginBottom: 12 }}>
        {snapEntries.map(([key, value]) => (
          <Descriptions.Item key={key} label={FIELD_LABELS[key] ?? key}>
            <span className="fp-num">{formatSnapshotVal(value)}</span>
          </Descriptions.Item>
        ))}
        {action.policy_version && (
          <Descriptions.Item label="制度版本">
            <span className="fp-mono">{action.policy_version}</span>
          </Descriptions.Item>
        )}
      </Descriptions>
      </details>

      {errorText && (
        <Alert
          type="error"
          showIcon
          message="执行未通过"
          description={errorText}
          style={{ marginBottom: 12 }}
        />
      )}

      {result && status === 'confirmed' && (
        <Alert
          type="success"
          showIcon
          message="操作成功"
          description={
            <details className="fp-details"><summary>查看业务回执</summary><span className="fp-mono">{JSON.stringify(result)}</span></details>
          }
          style={{ marginBottom: 12 }}
        />
      )}

      {isPending && (
        <Space>
          <Button
            type="primary"
            icon={<CheckCircleOutlined />}
            loading={loading === 'confirm'}
            disabled={loading !== null}
            title={meta.title}
            data-testid={`action-confirm-${action.id}`}
            onClick={() => handleResolve('confirm')}
          >
            确认执行
          </Button>
          <Button
            danger
            icon={<CloseCircleOutlined />}
            loading={loading === 'reject'}
            disabled={loading !== null}
            data-testid={`action-reject-${action.id}`}
            onClick={() => handleResolve('reject')}
          >
            取消
          </Button>
        </Space>
      )}
    </Card>
  );
}
