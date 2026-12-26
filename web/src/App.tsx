import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import {
  Badge,
  Button,
  Descriptions,
  Drawer,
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
  MenuOutlined,
  CalendarOutlined,
  CheckSquareOutlined,
  FileTextOutlined,
  LogoutOutlined,
  MessageOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  SwapOutlined,
  CloseOutlined,
} from '@ant-design/icons';
import {
  fetchDemoAccounts,
  fetchHealth,
  fetchMe,
  loginDemoAccount,
  logoutSession,
} from './api/client';
import { Brand } from './components/Brand';
import { LoginView } from './components/LoginView';
import { AssistantPage } from './pages/AssistantPage';
import type { DemoAccountItem, HealthResponse, UserProfile } from './types';

const ApprovalsPage = lazy(() => import('./pages/ApprovalsPage').then(m => ({ default: m.ApprovalsPage })));
const CalendarPage = lazy(() => import('./pages/CalendarPage').then(m => ({ default: m.CalendarPage })));
const RequestsPage = lazy(() => import('./pages/RequestsPage').then(m => ({ default: m.RequestsPage })));
const TracesPage = lazy(() => import('./pages/TracesPage').then(m => ({ default: m.TracesPage })));
const { Header, Content } = Layout;

export type TabKey = 'assistant' | 'requests' | 'calendar' | 'approvals' | 'traces';

const MENU_ITEMS = [
  { key: 'assistant', icon: <MessageOutlined />, label: '办公助手' },
  { key: 'requests', icon: <FileTextOutlined />, label: '我的申请' },
  { key: 'calendar', icon: <CalendarOutlined />, label: '日历与会议' },
  { key: 'approvals', icon: <CheckSquareOutlined />, label: '审批与待办' },
  { key: 'traces', icon: <NodeIndexOutlined />, label: '执行记录' },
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
  const [navOpen, setNavOpen] = useState(false);
  const [requestId, setRequestId] = useState<string>();
  const [calendarStart, setCalendarStart] = useState<string>();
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
    setRequestId(undefined);
    setCalendarStart(undefined);
    setUser(null);
    setNavOpen(false);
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
      setRequestId(undefined);
      setCalendarStart(undefined);
      setUser(me);
      setNavOpen(false);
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
    <div style={{ width: 300, maxWidth: "80vw" }}>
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
            onOpenCalendar={(date) => { setCalendarStart(date); setActiveTab('calendar'); }}
            onOpenRequests={id => { setRequestId(id); setActiveTab('requests'); }}
            onInspectRun={handleOpenTrace}
          />
        );
      case 'requests':
        return <RequestsPage initialId={requestId} key={user.id} user={user} />;
      case 'calendar':
        return <CalendarPage initialDate={calendarStart} key={user.id} user={user} />;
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
      : `Tracing: ${health.components.tracing ?? 'degraded'}`;  const nav = (
    <div className="fp-nav">
      <div className="fp-line"><Brand />
        <Button className="fp-mobile" type="text" aria-label="关闭导航" icon={<CloseOutlined />} onClick={() => setNavOpen(false)} />
      </div>
      <Menu mode="inline" selectedKeys={[activeTab]}
        items={[
          { type: 'group', label: '工作空间', children: MENU_ITEMS.slice(0, 4) },
          { type: 'divider' },
          { type: 'group', label: '运行与追踪', children: MENU_ITEMS.slice(4) },
        ]}
        onClick={({ key }) => {
          setRequestId(undefined);
          setCalendarStart(undefined);
          setActiveTab(key as TabKey);
          setNavOpen(false);
        }}
      />
      <div className="fp-account">
        {demoEnabled && demoAccounts.length > 0 && (
          <Dropdown menu={{ items: demoSwitchMenu }} trigger={['click']} placement="topLeft">
            <Button type="text" icon={<SwapOutlined />} loading={switching} data-testid="header-switch-account">切换账号</Button>
          </Dropdown>
        )}
        <div data-testid="current-user-info" className="fp-profile">
          <span className="fp-avatar">{user.display_name[0]}</span>
          <div><strong title={user.display_name}>{user.display_name}</strong>
            <small>{user.department_name} · {user.roles.map(r => ROLE_LABELS[r] ?? r).join(' / ')}</small>
          </div>
          <Button type="text" aria-label="退出" title="退出" data-testid="header-logout" icon={<LogoutOutlined />} onClick={() => void handleLogout()} />
        </div>
      </div>
    </div>
  );

  return (
    <Layout className="fp-shell">
      <aside className="fp-sidebar">{!navOpen && nav}</aside>
      <Drawer placement="left" width={268} open={navOpen} closable={false} destroyOnClose
        styles={{ body: { padding: 0 } }} onClose={() => setNavOpen(false)}>{nav}</Drawer>
      <Layout className="fp-main">
        <Header className="fp-header">
          <Button className="fp-mobile" type="text" aria-label="打开导航" icon={<MenuOutlined />} onClick={() => setNavOpen(true)} />
          <span className="fp-desk">工作空间　/　</span>
          <b>{MENU_ITEMS.find(item => item.key === activeTab)?.label}</b>
          <Popover trigger="click" placement="bottomRight" content={<>
            <p>FlowPilot v3.1 · {tracingLabel}</p>
            {healthContent}
            {!health && <Button onClick={() => void loadHealth()}>重试</Button>}
          </>}>
            <button className="fp-mode" data-testid="global-mode-badges">
              <span data-testid="health-status-badge"><Badge status={healthBadgeStatus(health?.status)} /></span>
              {health ? <>{llmModeLabel.replace('LLM: ', '')} · <span data-testid="travel-mode-badge">{travelModeLabel.replace('出行: ', '')}</span></> : '检查系统状态'}
            </button>
          </Popover>
          <span className="fp-desk">{new Date().toLocaleDateString('zh-CN', {timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric', weekday: 'long'})}</span>
        </Header>
        <Content key={activeTab} className={`fp-content fp-${activeTab}`}>
          <Suspense fallback={<Spin className="fp-loading" />}>{renderPage()}</Suspense>
        </Content>
      </Layout>
    </Layout>
  );
}
