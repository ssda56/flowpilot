import { Card, Typography } from 'antd';

export function TracesPage() {
  return (
    <Card title="执行详情">
      <Typography.Paragraph type="secondary">
        按 trace_id 展示节点、Agent、工具、耗时、token、数据模式与业务回执将在 M4 实现。
      </Typography.Paragraph>
    </Card>
  );
}
