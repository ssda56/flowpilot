import { useEffect, useState } from 'react';
import { message } from 'antd';
import { ApiError, fetchPendingAction, fetchRunDetail } from '../api/client';
import type { PendingActionItem, RunDetailResponse, RunEventItem } from '../types';

const LAST_RUN = 'fp_last_run_id';
const endEvents = ['run.completed', 'run.failed', 'run.cancelled', 'run.interrupt'];
const lifecycle = ['run.queued', 'run.running', 'run.resumed', ...endEvents, 'message'];
type Connection = 'idle' | 'connected' | 'reconnecting' | 'closed';

// Each refresh, resume or run change owns one snapshot/stream lifecycle.
export function useRunStream() {
  const [target, setTarget] = useState(() => ({ id: sessionStorage.getItem(LAST_RUN) }));
  const [runDetail, setRunDetail] = useState<RunDetailResponse | null>(null);
  const [liveEvents, setLiveEvents] = useState<RunEventItem[]>([]);
  const [actionItems, setActionItems] = useState<PendingActionItem[]>([]);
  const [sseState, setSseState] = useState<Connection>('idle');
  const [cardError, setCardError] = useState(false);
  const [syncing, setSyncing] = useState(!!target.id);

  function watchRun(id: string | null) {
    if (id) sessionStorage.setItem(LAST_RUN, id);
    else sessionStorage.removeItem(LAST_RUN);
    if (!id || id !== target.id) {
      setRunDetail(null);
      setLiveEvents([]);
      setActionItems([]);
    }
    setCardError(false);
    setSyncing(!!id);
    setSseState('idle');
    setTarget({ id });
  }

  useEffect(() => {
    const id = target.id;
    if (!id) return;
    let disposed = false;
    let stream: EventSource | null = null;
    let timer: number | undefined;
    let failures = 0;

    function stop() {
      window.clearTimeout(timer);
      stream?.close();
      stream = null;
    }

    function retry() {
      if (disposed) return;
      stop();
      setSseState('reconnecting');
      timer = window.setTimeout(sync, Math.min(8000, 500 * 2 ** Math.min(failures++, 4)));
    }

    async function sync() {
      if (disposed || !id) return;
      stop();
      try {
        const detail = await fetchRunDetail(id);
        if (disposed) return;
        setRunDetail(detail);
        setLiveEvents(detail.events);
        setSyncing(false);
        if (detail.status === 'running' || detail.status === 'queued') {
          setActionItems([]);
          const cursor = detail.events.reduce((seq, e) => Math.max(seq, e.seq), 0);
          connect(id, cursor);
          return;
        }
        setSseState('closed');
        const cards = await Promise.allSettled(detail.pending_action_ids.map(key => fetchPendingAction(key)));
        if (disposed) return;
        setActionItems(cards.flatMap(card => card.status === 'fulfilled' ? [card.value] : []));
        setCardError(cards.some(card => card.status === 'rejected'));
      } catch (error) {
        if (disposed) return;
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          message.warning('任务或确认卡不可用，请检查登录状态');
          watchRun(null);
          return;
        }
        retry();
      }
    }

    function connect(runId: string, cursor: number) {
      const url = '/api/runs/' + encodeURIComponent(runId) + '/events?after_seq=' + cursor;
      const source = new EventSource(url, { withCredentials: true });
      stream = source;
      // Also recover if a proxy holds an idle connection open without forwarding data.
      timer = window.setTimeout(retry, 20000);
      source.onopen = () => {
        if (source === stream) setSseState('connected');
      };
      source.onerror = () => {
        if (source === stream) retry();
      };
      function receive(ev: MessageEvent) {
        if (source !== stream) return;
        let item: RunEventItem;
        try {
          item = JSON.parse(ev.data);
        } catch {
          retry();
          return;
        }
        if (!Number.isSafeInteger(item?.seq) || item.seq <= cursor) return;
        cursor = item.seq;
        failures = 0;
        setLiveEvents(previous => [...previous, item]);
        if (endEvents.includes(item.event_type)) void sync();
      }
      for (const name of lifecycle) source.addEventListener(name, receive as EventListener);
    }

    void sync();
    return () => {
      disposed = true;
      stop();
    };
  }, [target]);

  return { runDetail, liveEvents, actionItems, sseState, syncing, watchRun, cardError,
    retryNow: () => watchRun(target.id) };
}
