import { useParticipants } from '../workbenchDefaults';
import { useRunStream } from '../hooks/useRunStream';
import { useEffect, useRef, useState, lazy, Suspense } from 'react';
import { Alert, Button, Card, Space, message, Spin } from 'antd';
import { NodeIndexOutlined, ReloadOutlined } from '@ant-design/icons';
import { ApiError, cancelChatRun, createChatRun, resumeChatRun } from '../api/client';
import { Welcome } from '../components/Welcome';
import type { HealthResponse, PendingActionItem, UserProfile } from '../types';

import { ChatComposer } from '../components/assistant/ChatComposer';
import { PageBoundary } from '../components/PageBoundary';

const ManualFormDrawer = lazy(() => import('../components/assistant/ManualFormDrawer'));
const RunPanel = lazy(() => import('../components/assistant/RunPanel'));
const ActionCard = lazy(() => import('../components/PendingActionCard').then(m => ({ default: m.PendingActionCard })));

interface AssistantPageProps {
  demo: boolean;
  user: UserProfile;
  health: HealthResponse | null;
  onOpenCalendar: (date: string) => void;
  onOpenRequests: (id?: string) => void;
  onInspectRun: (runId: string) => void;
}

export function AssistantPage({ user, demo, health, onInspectRun, onOpenCalendar, onOpenRequests }: AssistantPageProps) {
  const { directory, participants, colleague, loading: directoryLoading } = useParticipants(user.id, demo);
  const [inputText, setInputText] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [resuming, setResuming] = useState(false);
  const { runDetail, liveEvents, actionItems, sseState, syncing, watchRun, cardError, retryNow } = useRunStream();
  const [cancelling, setCancelling] = useState(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const [manualOpen, setManualOpen] = useState<boolean>();
  const [showHome, setShowHome] = useState(false);
  const [manualActions, setManualActions] = useState<PendingActionItem[]>([]);
  const handleSend = async () => {
    const text = inputText.trim();
    if (!text || busy) return;
    setSubmitting(true);
    try {
      const created = await createChatRun({ message: text });
      if (!mounted.current) return;
      setInputText('');
      watchRun(created.run_id);
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleResumeInterrupt = async (payload: Record<string, unknown> | string | number) => {
    if (!runDetail?.interrupt_id || resuming || syncing || cancelling) return;
    setResuming(true);
    try {
      await resumeChatRun(runDetail.id, {
        interrupt_id: runDetail.interrupt_id,
        expected_revision: runDetail.revision,
        payload,
      });
      if (!mounted.current) return;
      watchRun(runDetail.id);
    } catch (err) {
      if (!mounted.current) return;
      message.error(err instanceof ApiError ? err.detail : String(err));
      // A lost response does not mean the server rejected the resume.
      watchRun(runDetail.id);
    } finally {
      setResuming(false);
    }
  };

  const handleCancelRun = async () => {
    if (!runDetail || cancelling || resuming) return;
    setCancelling(true);
    try {
      await cancelChatRun(runDetail.id);
      message.info('已取消当前运行');
    } catch (err) {
      message.error(err instanceof ApiError ? err.detail : String(err));
    } finally {
      setCancelling(false);
      if (mounted.current) watchRun(runDetail.id);
    }
  };
  const isRunning = runDetail?.status === 'queued' || runDetail?.status === 'running';

  const busy = isRunning || submitting || resuming || syncing || cancelling || !!runDetail?.interrupt_id;
  const composer = (
    <ChatComposer {...{ demo, colleague, directoryLoading, runDetail, inputText, setInputText,
      busy, submitting, cancelling, handleCancelRun, handleSend }}
      cancelDisabled={syncing || resuming} openManual={() => setManualOpen(true)} />
  );
  const atHome = !runDetail && (!manualActions.length || showHome);
  function goHome() {
    watchRun(null);
    setShowHome(true);
  }

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      {sseState === 'reconnecting' && (
        <Alert type="warning" showIcon message="连接中断，正在自动恢复任务…"
          action={<Button size="small" onClick={retryNow}>立即重连</Button>} />
      )}
      {cardError && (
        <Alert type="warning" showIcon message="部分确认卡加载失败，已保留其他操作"
          action={<Button size="small" onClick={retryNow}>重新加载确认卡</Button>} />
      )}
      {syncing && !runDetail && <Alert type="info" showIcon message="正在同步任务…" />}
      {atHome ? (
        <Welcome name={user.display_name} onOpenCalendar={onOpenCalendar} onOpenRequests={onOpenRequests}>{composer}</Welcome>
      ) : <>
        {composer}
        {runDetail && <div className="fp-line fp-task-heading">
          <h2>当前任务</h2>
          <Space wrap>
            <Button icon={<ReloadOutlined />} disabled={resuming || cancelling} onClick={() => watchRun(runDetail.id)}>刷新</Button>
            <Button icon={<NodeIndexOutlined />} data-testid="inspect-run-trace-btn" onClick={() => onInspectRun(runDetail.id)}>执行详情</Button>
            {!busy && <Button onClick={goHome}>返回首页</Button>}
          </Space>
        </div>}
      </>}
      {runDetail && (
        <Suspense fallback={<Spin />}>
          <RunPanel {...{ runDetail, liveEvents, sseState, health, actionItems, demo, handleResumeInterrupt }}
            loading={resuming || syncing || cancelling}
            onEdit={() => { setInputText(runDetail.input_text); goHome(); }} />
        </Suspense>
      )}
      {!runDetail && !atHome && !busy && <Button onClick={goHome}>返回首页</Button>}
      {manualActions.length > 0 && (
        <Card className="fp-card" size="small" title="手动填写 · 操作记录">
          <Suspense fallback={<Spin />}>
            <Space direction="vertical" size={12} style={{ width: '100%' }}>
              {manualActions.map(act => <ActionCard key={act.id} action={act} />)}
            </Space>
          </Suspense>
        </Card>
      )}
      {manualOpen !== undefined && (
        <PageBoundary>
          <Suspense fallback={<Spin />}>
            <ManualFormDrawer {...{ demo, manualOpen, directory, participants }}
              onClose={() => setManualOpen(false)}
              onCreated={action => {
                setManualActions(prev => [action, ...prev]);
                setManualOpen(false);
                setShowHome(false);
              }} />
          </Suspense>
        </PageBoundary>
      )}
    </Space>
  );
}
