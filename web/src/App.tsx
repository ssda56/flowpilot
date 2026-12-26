import { useCallback, useEffect, useState } from 'react';
import {
  Badge,
  Button,
  Descriptions,
  Dropdown,
  Layout,
  Menu,
  Popover,
  Space,
  Spin,
  Tag,
  Typography,
  message,
} from 'antd';
import type { MenuProps } from 'antd';
import {
  ApiOutlined,
  CalendarOutlined,
  CheckSquareOutlined,
  FileTextOutlined,
  LogoutOutlined,
  MessageOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  SwapOutlined,
  UserOutlined,
} from '@ant-design/icons';
import {
  fetchDemoAccounts,
  fetchHealth,
  fetchMe,
  loginDemoAccount,
  logoutSession,
} from './api/client';
import { LoginView } from './components/LoginView';
import { ApprovalsPage } from './pages/ApprovalsPage';
import { AssistantPage } from './pages/AssistantPage';
import { CalendarPage } from './pages/CalendarPage';
import { RequestsPage } from './pages/RequestsPage';
import { TracesPage } from './pages/TracesPage';
import type { DemoAccountItem, HealthResponse, UserProfile } from './types';

const { Header, Sider, Content } = Layout;

export type TabKey = 'assistant' | 'requests' | 'calendar' | 'approvals' | 'traces';

const MENU_ITEMS = [
  { key: 'assistant', icon: <MessageOutlined />, label: '办公助手' },
  { key: 'requests', icon: <FileTextOutlined />, label: '我的申请' },
  { key: 'calendar', icon: <CalendarOutlined />, label: '日历与会议' },
  { key: 'approvals', icon: <CheckSquareOutlined />, label: '审批与待办' },
  { key: 'traces', icon: <NodeIndexOutlined />, label: '执行详情' },
];

const ROLE_LABELS: Record<string, string> = {
  employee: '员工',
  manager: '主管',
  hr: 'HR',
  admin: '管理员',
};

function healthBadgeStatus(status?: string): 'success' | 'warning' | 'error' | 'default' {
  if (status === 'ok') return 'success';
  if (status === 'degraded') return 'warning';
  if (status === 'unhealthy' || status === 'unavailable') return 'error';
  return 'default';
}

export default function App() {
  const [activeTab, setActiveTab] = useState<TabKey>('assistant');
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [demoAccounts, setDemoAccounts] = useState<DemoAccountItem[]>([]);
  const [demoEnabled, setDemoEnabled] = useState(false);
  const [switching, setSwitching] = useState(false);

  const loadHealth = useCallback(async () => {
    try {
      const h = await fetchHealth();
      setHealth(h);
    } catch {
      setHealth(null);
    }
  }, []);

  const loadSession = useCallback(async () => {
    setAuthChecking(true);
    try {
      const me = await fetchMe();
      setUser(me);
    } catch {
      setUser(null);
    } finally {
      setAuthChecking(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
    void loadSession();
    fetchDemoAccounts()
      .then((res) => {
        setDemoEnabled(res.enabled);
        setDemoAccounts(res.items);
      })
      .catch(() => {
        setDemoEnabled(false);
        setDemoAccounts([]);
      });
  }, [loadHealth, loadSession]);

  const handleLogout = async () => {
    try {
      await logoutSession();
    } catch {
      // ignore if already expired
    }
    sessionStorage.removeItem('fp_last_run_id');
    setUser(null);
    setSelectedRunId(null);
    message.info('已退出登录');
  };

  const handleSwitchDemoAccount = async (username: string) => {
    setSwitching(true);
    try {
      try {
        await logoutSession();
      } catch {
        // ignore if current session expired
      }
      await loginDemoAccount(username);
      const me = await fetchMe();
      sessionStorage.removeItem('fp_last_run_id');
      setSelectedRunId(null);
      setUser(me);
      message.success(`已切换至 ${me.display_name}`);
    } catch (err) {
      message.error(`切换账号失败: ${String(err)}`);
    } finally {
      setSwitching(false);
    }
  };

  const handleOpenTrace = (runId: string) => {
    setSelectedRunId(runId);
    setActiveTab('traces');
  };

  if (authChecking) {
    return (
      <div className="fp-login-bg">
        <Spin size="large" tip="正在校验会话..." />
      </div>
    );
  }

  if (!user) {
    return (
      <LoginView
        demoAccounts={demoAccounts}
        demoEnabled={demoEnabled}
        health={health}
        onAuthenticated={async () => {
          await loadSession();
          await loadHealth();
        }}
      />
    );
  }

  const demoSwitchMenu: MenuProps['items'] = demoAccounts.map((acc) => ({
    key: acc.username,
    disabled: acc.id === user.id,
    label: (
      <Space>
        <span className="fp-mono">{acc.id}</span>
        <span>{acc.display_name}</span>
        <Tag style={{ margin: 0 }}>{acc.department_name}</Tag>
      </Space>
    ),
    onClick: () => void handleSwitchDemoAccount(acc.username),
  }));

  const healthContent = health ? (
    <div style={{ width: 320 }}>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 8 }}>
        <Typography.Text strong>运行组件健康探测</Typography.Text>
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadHealth()}>
          刷新
        </Button>
      </Space>
      <Descriptions size="small" column={1} bordered>
        {Object.entries(health.components).map(([comp, st]) => (
          <Descriptions.Item key={comp} label={<span className="fp-mono">{comp}</span>}>
            <Badge
              status={
                st === 'ok'
                  ? 'success'
                  : st === 'disabled' || st === 'not_published'
                    ? 'default'
                    : 'error'
              }
              text={st}
            />
          </Descriptions.Item>
        ))}
      </Descriptions>
    </div>
  ) : (
    <Typography.Text type="secondary">无法获取健康状态</Typography.Text>
  );

  const renderPage = () => {
    switch (activeTab) {
      case 'assistant':
        return (
          <AssistantPage
            key={user.id}
            user={user}
            health={health}
            onInspectRun={handleOpenTrace}
          />
        );
      case 'requests':
        return <RequestsPage key={user.id} user={user} />;
      case 'calendar':
        return <CalendarPage key={user.id} user={user} />;
      case 'approvals':
        return <ApprovalsPage key={user.id} user={user} />;
      case 'traces':
        return (
          <TracesPage
            key={user.id}
            user={user}
            health={health}
            initialRunId={selectedRunId}
          />
        );
    }
  };

  const travelModeLabel =
    health?.modes.travel_mode === 'live' ? '出行: Live 实时' : '出行: Replay 回放';
  const llmModeLabel =
    health?.modes.llm_provider === 'mock'
      ? 'LLM: Mock'
      : `LLM: ${health?.modes.llm_provider ?? 'unknown'}`;
  const tracingLabel = !health?.modes.langfuse_enabled
    ? 'Tracing: 关闭'
    : health.components.tracing === 'ok'
      ? 'Tracing: 在线'
      : `Tracing: ${health.components.tracing ?? 'degraded'}`;

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Header className="fp-header">
        <Space size={16}>
          <Space size={8}>
            <ApiOutlined style={{ color: '#60a5fa', fontSize: 20 }} />
            <Typography.Title level={4} style={{ color: '#fff', margin: 0, fontWeight: 600 }}>
              FlowPilot v3.1
            </Typography.Title>
          </Space>

          {health && (
            <Space size={6} data-testid="global-mode-badges">
              <Popover content={healthContent} trigger="click" placement="bottomLeft">
                <Tag
                  color={health.status === 'ok' ? 'green' : 'orange'}
                  style={{ cursor: 'pointer', margin: 0 }}
                  data-testid="health-status-badge"
                >
                  <Badge status={healthBadgeStatus(health.status)} />
                  <span style={{ marginLeft: 6 }}>健康: {health.status}</span>
                </Tag>
              </Popover>
              <Tag color="geekblue" style={{ margin: 0 }}>
                {llmModeLabel}
              </Tag>
              <Tag
                color={health.modes.travel_mode === 'live' ? 'green' : 'gold'}
                style={{ margin: 0 }}
                data-testid="travel-mode-badge"
              >
                {travelModeLabel}
              </Tag>
              <Tag color={health.modes.langfuse_enabled ? 'purple' : 'default'} style={{ margin: 0 }}>
                {tracingLabel}
              </Tag>
            </Space>
          )}
        </Space>

        <Space size={12}>
          <Space size={6} data-testid="current-user-info">
            <UserOutlined style={{ color: '#cbd5e1' }} />
            <Typography.Text style={{ color: '#f8fafc', fontWeight: 500 }}>
              {user.display_name}
            </Typography.Text>
            <Tag color="cyan" style={{ margin: 0 }}>
              {user.department_name}
            </Tag>
            {user.roles.map((role) => (
              <Tag key={role} color="blue" style={{ margin: 0 }}>
                {ROLE_LABELS[role] ?? role}
              </Tag>
            ))}
          </Space>

          {demoEnabled && demoAccounts.length > 0 && (
            <Dropdown menu={{ items: demoSwitchMenu }} trigger={['click']}>
              <Button
                size="small"
                ghost
                icon={<SwapOutlined />}
                loading={switching}
                data-testid="header-switch-account"
              >
                切换账号
              </Button>
            </Dropdown>
          )}

          <Button
            size="small"
            ghost
            danger
            icon={<LogoutOutlined />}
            data-testid="header-logout"
            onClick={() => void handleLogout()}
          >
            退出
          </Button>
        </Space>
      </Header>

      <Layout>
        <Sider width={212} className="fp-sider">
          <Menu
            mode="inline"
            selectedKeys={[activeTab]}
            items={MENU_ITEMS}
            onClick={({ key }) => setActiveTab(key as TabKey)}
            style={{ height: '100%', borderRight: 0, paddingTop: 12 }}
          />
        </Sider>
        <Content style={{ padding: 24, maxWidth: 1480, width: '100%', margin: '0 auto' }}>
          {renderPage()}
        </Content>
      </Layout>
    </Layout>
  );
}
