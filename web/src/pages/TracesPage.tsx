import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Empty,
  Input,
  List,
  Row,
  Space,
  Table,
  Tag,
  Timeline,
  Typography,
  message,
} from 'antd';
import {
  NodeIndexOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  ApiError,
  fetchMyRuns,
  fetchPendingAction,
  fetchRunDetail,
} from '../api/client';
import type {
  CallTraceItem,
  HealthResponse,
  PendingActionItem,
  RunDetailResponse,
  RunSummaryItem,
  UserProfile,
} from '../types';

const STATUS_COLOR: Record<string, string> = {
  completed: 'success',
  waiting_interrupt: 'warning',
  running: 'processing',
  queued: 'default',
  failed: 'error',
  cancelled: 'default',
};

interface TracesPageProps {
  user: UserProfile;
  health: HealthResponse | null;
  initialRunId: string | null;
}

export function TracesPage({ user, health, initialRunId }: TracesPageProps) {
  const [runs, setRuns] = useState<RunSummaryItem[]>([]);
  const [searchId, setSearchId] = useState(initialRunId ?? '');
  const [detail, setDetail] = useState<RunDetailResponse | null>(null);
  const [receipts, setReceipts] = useState<PendingActionItem[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const loadRunDetail = useCallback(async (runId: string) => {
    const trimmed = runId.trim();
    if (!trimmed) return;
    setLoadingDetail(true);
    try {
      const res = await fetchRunDetail(trimmed);
      setDetail(res);
      setSearchId(res.id);
      if (res.pending_action_ids.length > 0) {
        const acts = await Promise.all(
          res.pending_action_ids.map((id) => fetchPendingAction(id).catch(() => null)),
        );
        setReceipts(acts.filter((x): x is PendingActionItem => x !== null));
      } else {
        setReceipts([]);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? `[${err.status}] ${err.detail}` : String(err));
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  const loadRuns = useCallback(async () => {
    setLoadingList(true);
    try {
      const res = await fetchMyRuns();
      setRuns(res.items);
      if (!initialRunId && res.items.length > 0 && !detail) {
        void loadRunDetail(res.items[0].id);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setLoadingList(false);
    }
  }, [detail, initialRunId, loadRunDetail]);

  useEffect(() => {
    void loadRuns();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (initialRunId) {
      void loadRunDetail(initialRunId);
    }
  }, [initialRunId, loadRunDetail]);

  const budget = (detail?.output_json?.budget ?? null) as Record<string, unknown> | null;

  return (
    <Row gutter={16}>
      {/* Left: Recent Runs */}
      <Col xs={24} lg={8}>
        <Card
          className="fp-card"
          title={
            <Space>
              <NodeIndexOutlined style={{ color: '#1d4ed8' }} />
              <span>最近运行（{user.id}）</span>
            </Space>
          }
          extra={
            <Button size="small" icon={<ReloadOutlined />} loading={loadingList} onClick={() => void loadRuns()} />
          }
        >
          <Space.Compact style={{ width: '100%', marginBottom: 12 }}>
            <Input
              placeholder="输入 run_id 精确查询..."
              value={searchId}
              onChange={(e) => setSearchId(e.target.value)}
              onPressEnter={() => void loadRunDetail(searchId)}
              data-testid="trace-search-input"
            />
            <Button
              type="primary"
              icon={<SearchOutlined />}
              onClick={() => void loadRunDetail(searchId)}
              data-testid="trace-search-btn"
            >
              查询
            </Button>
          </Space.Compact>

          <List
            size="small"
            loading={loadingList}
            dataSource={runs}
            locale={{ emptyText: '暂无运行记录' }}
            renderItem={(item) => (
              <List.Item
                style={{
                  cursor: 'pointer',
                  background: detail?.id === item.id ? '#eff6ff' : undefined,
                  borderRadius: 8,
                  padding: '8px 10px',
                  marginBottom: 4,
                }}
                onClick={() => void loadRunDetail(item.id)}
              >
                <Space direction="vertical" size={2} style={{ width: '100%' }}>
                  <Space style={{ width: '100%', justifyContent: 'space-between' }}>
                    <span className="fp-mono">{item.id}</span>
                    <Tag color={STATUS_COLOR[item.status] ?? 'default'}>{item.status}</Tag>
                  </Space>
                  <Typography.Text ellipsis style={{ fontSize: 12 }}>
                    {item.input_text}
                  </Typography.Text>
                  <Space size={6}>
                    {item.route && <Tag style={{ margin: 0 }}>{item.route}</Tag>}
                    <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                      {item.created_at.slice(0, 19).replace('T', ' ')}
                    </Typography.Text>
                  </Space>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      </Col>

      {/* Right: Detailed Trace View */}
      <Col xs={24} lg={16}>
        {detail ? (
          <Space direction="vertical" size={16} style={{ width: '100%' }} data-testid="trace-detail-panel">
            <Card
              className="fp-card"
              loading={loadingDetail}
              title={
                <Space wrap>
                  <span>运行执行详情</span>
                  <Tag className="fp-mono" color="blue">
                    {detail.id}
                  </Tag>
                  <Tag color={STATUS_COLOR[detail.status] ?? 'default'}>{detail.status}</Tag>
                  {detail.tracing_degraded && <Tag color="error">tracing_degraded</Tag>}
                </Space>
              }
            >
              <Alert
                type="info"
                showIcon
                message="仅展示脱敏追踪事件与摘要，严禁回显凭据、Cookie 或原始敏感连接串。"
                style={{ marginBottom: 12 }}
              />

              <Descriptions size="small" column={2} bordered>
                <Descriptions.Item label="Thread ID">
                  <span className="fp-mono">{detail.thread_id}</span>
                </Descriptions.Item>
                <Descriptions.Item label="固定路由">
                  <Tag color="geekblue">{detail.route ?? '—'}</Tag>
                </Descriptions.Item>
                <Descriptions.Item label="数据模式">
                  <Space size={4} wrap>
                    <Tag>LLM: {health?.modes.llm_provider ?? 'mock'}</Tag>
                    <Tag>Agent: {health?.modes.agent_mode ?? 'delegated'}</Tag>
                    <Tag color={health?.modes.travel_mode === 'live' ? 'green' : 'gold'}>
                      Travel: {health?.modes.travel_mode ?? 'replay'}
                    </Tag>
                  </Space>
                </Descriptions.Item>
                <Descriptions.Item label="版本号 / 修订">rev {detail.revision}</Descriptions.Item>
                {budget && (
                  <Descriptions.Item label="执行预算消耗" span={2}>
                    <span className="fp-mono">
                      Office LLM: {String(budget.office_llm_calls ?? 0)} / Travel LLM:{' '}
                      {String(budget.travel_llm_calls ?? 0)} / MCP:{' '}
                      {String(budget.mcp_calls ?? 0)} / 耗时:{' '}
                      {String(budget.elapsed_seconds ?? 0)}s
                    </span>
                  </Descriptions.Item>
                )}
              </Descriptions>
            </Card>

            {/* Agent & Tool Call Traces */}
            <Card className="fp-card" size="small" title={`Agent 与工具调用明细 (${detail.call_traces.length})`}>
              <Table<CallTraceItem>
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={detail.call_traces}
                columns={[
                  { title: 'Agent', dataIndex: 'agent_name', render: (v: string) => <Tag>{v}</Tag> },
                  { title: '类型', dataIndex: 'call_type', render: (v: string) => <Tag color="blue">{v}</Tag> },
                  { title: '目标', dataIndex: 'target_name', render: (v: string) => <span className="fp-mono">{v}</span> },
                  {
                    title: '状态',
                    dataIndex: 'status',
                    render: (v: string) => (
                      <Tag color={v === 'ok' || v === 'SUCCESS' ? 'success' : 'warning'}>{v}</Tag>
                    ),
                  },
                  {
                    title: '耗时 (ms)',
                    dataIndex: 'latency_ms',
                    render: (v: number) => <span className="fp-num">{v} ms</span>,
                  },
                  {
                    title: '脱敏输出摘要 (token / 重试 / 缓存)',
                    dataIndex: 'output_summary',
                    render: (v: Record<string, unknown>) => (
                      <Typography.Text className="fp-mono" style={{ fontSize: 11 }}>
                        {JSON.stringify(v)}
                      </Typography.Text>
                    ),
                  },
                ]}
              />
            </Card>

            {/* Node Events Timeline */}
            <Card className="fp-card" size="small" title={`节点事件流 (${detail.events.length})`}>
              <Timeline
                items={detail.events.map((ev) => ({
                  color: ev.event_type.includes('failed') ? 'red' : 'blue',
                  children: (
                    <Space direction="vertical" size={2}>
                      <Space>
                        <Tag className="fp-mono">#{ev.seq}</Tag>
                        <Typography.Text strong className="fp-mono">
                          {ev.event_type}
                        </Typography.Text>
                        {ev.created_at && (
                          <Typography.Text type="secondary" className="fp-mono">
                            {ev.created_at}
                          </Typography.Text>
                        )}
                      </Space>
                      <Typography.Text type="secondary" className="fp-mono">
                        {JSON.stringify(ev.payload)}
                      </Typography.Text>
                    </Space>
                  ),
                }))}
              />
            </Card>

            {/* Final Business Receipts */}
            {receipts.length > 0 && (
              <Card className="fp-card" size="small" title="最终业务确认回执">
                <List
                  size="small"
                  dataSource={receipts}
                  renderItem={(act) => (
                    <List.Item>
                      <Space direction="vertical" size={2} style={{ width: '100%' }}>
                        <Space>
                          <Tag color="blue">{act.action_type}</Tag>
                          <span className="fp-mono">{act.id}</span>
                          <Tag color={act.status === 'confirmed' ? 'success' : 'default'}>
                            {act.status}
                          </Tag>
                        </Space>
                        <Typography.Text type="secondary" className="fp-mono">
                          {act.result_json ? JSON.stringify(act.result_json) : '尚未确认落库'}
                        </Typography.Text>
                      </Space>
                    </List.Item>
                  )}
                />
              </Card>
            )}
          </Space>
        ) : (
          <Card className="fp-card">
            <Empty description="请在左侧选择一次运行，或输入 run_id 查询执行轨迹" />
          </Card>
        )}
      </Col>
    </Row>
  );
}
