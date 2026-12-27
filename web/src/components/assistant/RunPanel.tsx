import { Col, Row, Space } from 'antd';
import type { ComponentProps } from 'react';
import { RunProgress } from './RunProgress';
import { InterruptCard } from './InterruptCard';
import { RunResult } from './RunResult';

type Props = ComponentProps<typeof RunProgress> & ComponentProps<typeof InterruptCard> & ComponentProps<typeof RunResult>;

export default function RunPanel(props: Props) {
  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={8}><RunProgress {...props} /></Col>
      <Col xs={24} lg={16}>
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <InterruptCard key={props.runDetail.interrupt_id} {...props} />
          <RunResult {...props} />
        </Space>
      </Col>
    </Row>
  );
}
