import { Badge, Button, Descriptions, Space, Typography } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import type { HealthResponse } from '../types';

export default function HealthDetails({ health, loadHealth }: {
  health: HealthResponse | null;
  loadHealth: () => Promise<void>;
}) {
  return health ? (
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
}
