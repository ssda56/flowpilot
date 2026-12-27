import { workbenchDates } from '../../workbenchDefaults';
import { useState } from 'react';
import { Button, Card, Input, Radio, Space, Tag, Typography } from 'antd';
import type { RunDetailResponse } from '../../types';

interface Props {
  runDetail: RunDetailResponse;
  loading: boolean;
  handleResumeInterrupt: (payload: Record<string, unknown>) => void;
  demo: boolean;
}

export function InterruptCard({ runDetail, loading, handleResumeInterrupt, demo }: Props) {
  const dates = workbenchDates(demo);
  const [clarifyAnswer, setClarifyAnswer] = useState('');
  const [selectedSlotIdx, setSelectedSlotIdx] = useState<number>(0);
  const output = runDetail?.output_json ?? {};
  const interruptPayload =
    runDetail?.status === 'waiting_interrupt'
      ? (output.interrupt as Record<string, unknown> | undefined)
      : undefined;
  if (!interruptPayload) return null;
  return (
    <Card
      className="fp-card"
      style={{ borderColor: '#f59e0b', background: '#fffbeb' }}
      data-testid="interrupt-card"
      title={
        <Space>
          <Tag color="warning">需要补充信息</Tag>
          <span className="fp-mono">{runDetail.interrupt_id}</span>
          <Tag>rev {runDetail.revision}</Tag>
        </Space>
      }
    >
      <Typography.Paragraph strong>
        {String(interruptPayload.question ?? '请补充信息以继续执行：')}
      </Typography.Paragraph>

      {interruptPayload.interrupt_type === 'select_slot' &&
      Array.isArray(interruptPayload.options) ? (
        <Space direction="vertical" style={{ width: '100%' }}>
          <Radio.Group
            value={selectedSlotIdx}
            onChange={(e) => setSelectedSlotIdx(e.target.value)}
            style={{ width: '100%' }}
          >
            <Space direction="vertical" style={{ width: '100%' }}>
              {(
                interruptPayload.options as Array<{
                  start_at: string;
                  end_at: string;
                }>
              ).map((slot, idx) => (
                <Radio
                  key={`${slot.start_at}-${idx}`}
                  value={idx}
                  data-testid={`slot-option-${idx}`}
                >
                  <span className="fp-mono">
                    方案 {idx + 1}: {slot.start_at} ~ {slot.end_at}
                  </span>
                </Radio>
              ))}
            </Space>
          </Radio.Group>
          <Button
            type="primary"
            loading={loading}
            data-testid="interrupt-resume-btn"
            onClick={() => {
              const opts = interruptPayload.options as Array<{
                start_at: string;
                end_at: string;
              }>;
              const chosen = opts[selectedSlotIdx] ?? opts[0];
              void handleResumeInterrupt({
                slot_index: selectedSlotIdx,
                start_at: chosen.start_at,
                end_at: chosen.end_at,
              });
            }}
          >
            确认选择该时段并继续
          </Button>
        </Space>
      ) : (
        <Space direction="vertical" style={{ width: '100%' }}>
          {Array.isArray(interruptPayload.options) &&
            interruptPayload.options.length > 0 && (
              <Space wrap>
                {(interruptPayload.options as unknown[]).map((opt, idx) => (
                  <Button
                    key={idx}
                    size="small"
                    onClick={() => setClarifyAnswer(String(opt))}
                  >
                    {String(opt)}
                  </Button>
                ))}
              </Space>
            )}
          <Space.Compact style={{ width: '100%' }}>
            <Input
              value={clarifyAnswer}
              onChange={(e) => setClarifyAnswer(e.target.value)}
              placeholder={`输入补充说明（例如：${dates.leave} 到 ${dates.leaveEnd}）`}
              data-testid="clarify-input"
            />
            <Button
              type="primary"
              loading={loading}
              disabled={!clarifyAnswer.trim()}
              data-testid="interrupt-resume-btn"
              onClick={() =>
                void handleResumeInterrupt({ answer: clarifyAnswer.trim() })
              }
            >
              提交并继续
            </Button>
          </Space.Compact>
        </Space>
      )}
    </Card>
  );
}
