import type { useRunStream } from '../../hooks/useRunStream';
import { Alert, Button, Card, Steps, Tag, Typography } from 'antd';
import type { RunDetailResponse, RunEventItem } from '../../types';

const eventLabels: Record<string, string> = {
  'run.queued': '任务已排队', 'run.running': '开始处理请求', 'run.interrupt': '等待补充信息',
  'run.resumed': '已收到补充信息', 'run.completed': '处理完成', 'run.failed': '处理失败',
  'run.cancelled': '任务已取消',
};

interface Props {
  runDetail: RunDetailResponse;
  liveEvents: RunEventItem[];
  sseState: ReturnType<typeof useRunStream>['sseState'];
  onEdit: () => void;
}

export function RunProgress({ runDetail, liveEvents, sseState, onEdit }: Props) {
  const isRunning = runDetail?.status === 'queued' || runDetail?.status === 'running';
  return (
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
          {{ idle:'等待中', connected:'实时更新', reconnecting:'重连中', closed:runDetail.interrupt_id ? '等待确认' : '已同步' }[sseState]}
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
          title: eventLabels[ev.event_type] ?? ev.event_type,
          description: (
            <Typography.Text type="secondary" className="fp-mono">
              #{ev.seq} {ev.event_type}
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
          message="任务未完成"
          action={<Button size="small" onClick={onEdit}>重新编辑</Button>}
          description={runDetail.error_message || runDetail.error_code}
          style={{ marginTop: 12 }}
        />
      )}
    </Card>
  );
}
