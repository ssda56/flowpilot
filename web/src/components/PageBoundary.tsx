import { Component, type ReactNode } from 'react';
import { Alert, Button } from 'antd';

export class PageBoundary extends Component<{ children: ReactNode }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <Alert showIcon type="error" message="页面加载失败"
        description="请检查网络后重新加载。未保存的表单内容可能会丢失。"
        action={<Button onClick={() => window.location.reload()}>重新加载</Button>} />
    );
  }
}
