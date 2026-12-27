import { Alert, Card, Collapse, List, Space, Tag, Typography } from 'antd';
import { PendingActionCard } from '../PendingActionCard';
import type { ConflictReport, HealthResponse, PendingActionItem, RunDetailResponse } from '../../types';

interface Props {
  runDetail: RunDetailResponse;
  health: HealthResponse | null;
  actionItems: PendingActionItem[];
}

export function RunResult({ runDetail, health, actionItems }: Props) {
  const output = runDetail?.output_json ?? {};
  const conflicts = output.conflicts as ConflictReport | undefined;
  const travelPlan = output.travel_plan as Record<string, unknown> | undefined;
  const evidences = Array.isArray(output.evidences)
    ? (output.evidences as Array<Record<string, unknown>>)
    : [];
  const summaryText = typeof output.summary === 'string' ? output.summary : '';
  const summaries = Array.isArray(output.action_cards)
    ? output.action_cards as Array<{ action_id: string; summary?: string }> : [];
  return (
    <>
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
          相关操作（{actionItems.length} 项）
        </Typography.Text>
        {actionItems.map((act) => (
          <PendingActionCard
            key={act.id}
            action={act}
            summary={summaries.find(card => card.action_id === act.id)?.summary}
          />
        ))}
      </Space>
    )}
    </>
  );
}
