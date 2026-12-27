import { workbenchDates } from '../../workbenchDefaults';
import { Button, Input, Space } from 'antd';
import { FormOutlined, ArrowUpOutlined, CalendarOutlined, CoffeeOutlined, CarOutlined, BookOutlined, StopOutlined } from '@ant-design/icons';
import type { RunDetailResponse } from '../../types';

interface Props {
  demo: boolean;
  colleague?: string;
  directoryLoading: boolean;
  runDetail: RunDetailResponse | null;
  inputText: string;
  setInputText: (text: string) => void;
  busy: boolean;
  submitting: boolean;
  cancelling: boolean;
  cancelDisabled: boolean;
  handleCancelRun: () => void;
  handleSend: () => void;
  openManual: () => void;
}

export function ChatComposer({
  demo, colleague, directoryLoading, runDetail, inputText, setInputText,
  busy, submitting, cancelling, cancelDisabled, handleCancelRun, handleSend, openManual,
}: Props) {
  const dates = workbenchDates(demo);
  const prompts = {
    leave: { label: '请假并处理冲突会议', text: `我要在 ${dates.leave} 到 ${dates.leaveEnd} 请年假并处理冲突会议` },
    trip: { label: '上海差旅规划', text: `帮我规划 ${dates.trip} 到 ${dates.tripEnd} 去上海出差` },
    meeting: {
      label: '多人约会选时段',
      text: `帮我${colleague ? '和 ' + colleague : ''} 在 ${dates.meeting} 安排会议，时长 60 分钟`,
    },
    policy: { label: '查询年假余额与制度', text: `查询我 ${dates.year} 年的年假余额和年假审批制度` },
  };
  const isRunning = runDetail?.status === 'queued' || runDetail?.status === 'running';
  return (
    <>
      <div className="fp-composer">
        <Input.TextArea
          variant="borderless"
          autoSize={{minRows: runDetail ? 1 : 3, maxRows: 7}}
          value={inputText}
          aria-label="办公需求"
          onChange={e => setInputText(e.target.value)}
          onPressEnter={e => {
            if (e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            void handleSend();
          }}
          placeholder="说说你要办的事，例如「下周一请假，帮我看看有没有冲突」"
          disabled={busy}
          data-testid="chat-input"
        />
        <div className="fp-line">
          <Button icon={<FormOutlined />} data-testid="open-manual-form-btn" onClick={openManual}>手动填写</Button>
          <Space>
            {isRunning || runDetail?.interrupt_id ? <Button disabled={cancelDisabled} loading={cancelling} danger icon={<StopOutlined />} onClick={() => void handleCancelRun()}>取消</Button> :
              <span className="fp-desk fp-hint">Enter 发送</span>}
            <Button type="primary" aria-label="发送" className="fp-send" icon={<ArrowUpOutlined />}
              loading={submitting} disabled={busy || !inputText.trim()}
              data-testid="chat-send-btn" onClick={() => void handleSend()} />
          </Space>
        </div>
      </div>
      <div className={runDetail ? 'fp-quick compact' : 'fp-quick'}>
        {[
          {prompt: prompts.leave, title:'请年假', hint:'核对余额与冲突', icon: <CoffeeOutlined />, color:''},
          {prompt: prompts.meeting, title:'安排会议', hint:'查找共同空闲', icon:<CalendarOutlined />,color:'teal'},
          {prompt: prompts.trip, title:'规划差旅', hint:'查询路线和预算', icon:<CarOutlined />, color:'purple'},
          {prompt: prompts.policy, title:'查询制度', hint:'查看适用条款', icon:<BookOutlined />, color:'amber'},
        ].map(({prompt,title,hint,icon,color}) =>
          <button key={title} onClick={() => setInputText(prompt.text)}
            disabled={busy || (prompt === prompts.meeting && directoryLoading)}
            data-testid={`quick-prompt-${prompt.label}`}>
            <span className={'fp-tile '+color}>{icon}</span>
            <span><strong>{title}</strong><small>{hint}</small></span>
          </button>)}
      </div>
    </>
  );
}
