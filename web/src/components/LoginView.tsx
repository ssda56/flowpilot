import { useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Divider,
  Form,
  Input,
  Space,
  Tag,
  Typography,
  message,
} from 'antd';
import { LockOutlined, SafetyOutlined, UserOutlined } from '@ant-design/icons';
import { ApiError, loginDemoAccount, loginWithPassword } from '../api/client';
import type { DemoAccountItem, HealthResponse, UserProfile } from '../types';

const ROLE_COLOR: Record<string, string> = {
  employee: 'blue',
  manager: 'purple',
  hr: 'magenta',
  admin: 'red',
};

interface LoginViewProps {
  demoAccounts: DemoAccountItem[];
  demoEnabled: boolean;
  health: HealthResponse | null;
  onAuthenticated: (user: UserProfile) => Promise<void> | void;
}

export function LoginView({
  demoAccounts,
  demoEnabled,
  health,
  onAuthenticated,
}: LoginViewProps) {
  const [loading, setLoading] = useState(false);
  const [switchingId, setSwitchingId] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handlePasswordLogin = async (values: { username: string; password: string }) => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await loginWithPassword(values.username.trim(), values.password);
      message.success(`欢迎回来，${res.user.display_name}`);
      await onAuthenticated(res.user);
    } catch (err) {
      const text = err instanceof ApiError ? err.detail : String(err);
      setErrorMsg(text);
    } finally {
      setLoading(false);
    }
  };

  const handleDemoSwitch = async (username: string) => {
    setSwitchingId(username);
    setErrorMsg(null);
    try {
      const res = await loginDemoAccount(username);
      message.success(`已切换至演示账号：${res.user.display_name}`);
      await onAuthenticated(res.user);
    } catch (err) {
      const text = err instanceof ApiError ? err.detail : String(err);
      setErrorMsg(text);
    } finally {
      setSwitchingId(null);
    }
  };

  return (
    <div className="fp-login-bg">
      <Card
        className="fp-card"
        style={{ width: 520, maxWidth: '100%' }}
        styles={{ body: { padding: 32 } }}
      >
        <Space direction="vertical" size={4} style={{ width: '100%', marginBottom: 20 }}>
          <Space align="center">
            <SafetyOutlined style={{ fontSize: 26, color: '#1d4ed8' }} />
            <Typography.Title level={3} style={{ margin: 0 }}>
              FlowPilot v3.1 智能办公工作台
            </Typography.Title>
          </Space>
          <Typography.Text type="secondary">
            HttpOnly 会话 Cookie + CSRF 防护 · 所有权限与数据校验均由服务端裁决
          </Typography.Text>
          {health && (
            <Space wrap style={{ marginTop: 8 }}>
              <Tag color={health.status === 'ok' ? 'success' : 'warning'}>
                系统状态: {health.status}
              </Tag>
              <Tag color="blue">LLM: {health.modes.llm_provider}</Tag>
              <Tag color={health.modes.travel_mode === 'live' ? 'green' : 'gold'}>
                出行数据: {health.modes.travel_mode === 'live' ? '实时查询 (Live)' : '回放数据 (Replay)'}
              </Tag>
            </Space>
          )}
        </Space>

        {errorMsg && (
          <Alert
            type="error"
            showIcon
            message={errorMsg}
            style={{ marginBottom: 16 }}
          />
        )}

        <Form layout="vertical" onFinish={handlePasswordLogin} autoComplete="off">
          <Form.Item
            label="账号"
            name="username"
            rules={[{ required: true, message: '请输入账号（如 E01 / M01 / H01）' }]}
          >
            <Input
              prefix={<UserOutlined />}
              placeholder="输入账号（如 E01）"
              size="large"
              data-testid="login-username"
            />
          </Form.Item>
          <Form.Item
            label="密码"
            name="password"
            rules={[{ required: true, message: '请输入密码' }]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              placeholder="输入密码"
              size="large"
              data-testid="login-password"
            />
          </Form.Item>
          <Button
            type="primary"
            htmlType="submit"
            size="large"
            block
            loading={loading}
            data-testid="login-submit"
          >
            登录工作台
          </Button>
        </Form>

        {demoEnabled && demoAccounts.length > 0 && (
          <>
            <Divider plain>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                开发环境快捷演示账号切换（无前端硬编码凭据）
              </Typography.Text>
            </Divider>
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              {demoAccounts.map((acc) => (
                <Button
                  key={acc.id}
                  block
                  loading={switchingId === acc.username}
                  disabled={switchingId !== null && switchingId !== acc.username}
                  data-testid={`demo-login-${acc.id}`}
                  onClick={() => handleDemoSwitch(acc.username)}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    height: 40,
                  }}
                >
                  <span>
                    <strong className="fp-mono" style={{ marginRight: 8 }}>
                      {acc.id}
                    </strong>
                    {acc.display_name}
                  </span>
                  <Space size={4}>
                    <Tag style={{ margin: 0 }}>{acc.department_name}</Tag>
                    {acc.roles.map((r) => (
                      <Tag key={r} color={ROLE_COLOR[r] ?? 'default'} style={{ margin: 0 }}>
                        {r}
                      </Tag>
                    ))}
                  </Space>
                </Button>
              ))}
            </Space>
          </>
        )}
      </Card>
    </div>
  );
}
