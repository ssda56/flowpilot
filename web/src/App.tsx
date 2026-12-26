import { useState } from 'react';
import { Layout, Menu, Typography } from 'antd';
import {
  CalendarOutlined,
  CheckSquareOutlined,
  FileTextOutlined,
  MessageOutlined,
  NodeIndexOutlined,
} from '@ant-design/icons';
import { AssistantPage } from './pages/AssistantPage';
import { RequestsPage } from './pages/RequestsPage';
import { CalendarPage } from './pages/CalendarPage';
import { ApprovalsPage } from './pages/ApprovalsPage';
import { TracesPage } from './pages/TracesPage';

const { Header, Sider, Content } = Layout;

type TabKey = 'assistant' | 'requests' | 'calendar' | 'approvals' | 'traces';

const MENU_ITEMS = [
  { key: 'assistant', icon: <MessageOutlined />, label: '办公助手' },
  { key: 'requests', icon: <FileTextOutlined />, label: '我的申请' },
  { key: 'calendar', icon: <CalendarOutlined />, label: '日历与会议' },
  { key: 'approvals', icon: <CheckSquareOutlined />, label: '审批与待办' },
  { key: 'traces', icon: <NodeIndexOutlined />, label: '执行详情' },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<TabKey>('assistant');

  const renderPage = () => {
    switch (activeTab) {
      case 'assistant':
        return <AssistantPage />;
      case 'requests':
        return <RequestsPage />;
      case 'calendar':
        return <CalendarPage />;
      case 'approvals':
        return <ApprovalsPage />;
      case 'traces':
        return <TracesPage />;
    }
  };

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Header style={{ display: 'flex', alignItems: 'center', padding: '0 24px' }}>
        <Typography.Title level={4} style={{ color: '#fff', margin: 0 }}>
          FlowPilot v3.1 智能办公工作台
        </Typography.Title>
      </Header>
      <Layout>
        <Sider width={200} theme="light">
          <Menu
            mode="inline"
            selectedKeys={[activeTab]}
            items={MENU_ITEMS}
            onClick={({ key }) => setActiveTab(key as TabKey)}
            style={{ height: '100%' }}
          />
        </Sider>
        <Content style={{ padding: 24 }}>{renderPage()}</Content>
      </Layout>
    </Layout>
  );
}
