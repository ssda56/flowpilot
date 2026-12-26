import { useEffect, useState } from 'react';
import { Button, Skeleton, Tag } from 'antd';
import { CarOutlined, CoffeeOutlined, RightOutlined } from '@ant-design/icons';
import { fetchCalendarEvents, fetchMyRequests } from '../api/client';
import type { CalendarEventItem, OARequestItem } from '../types';
import { STATUS_TAG } from '../requestStatus';

const clock = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Shanghai',
});

function useSummary<T>(load: () => Promise<T[]>, key: string) {
  const [items, setItems] = useState<T[]>();
  const [error, setError] = useState(false);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    let ignore = false;
    setError(false);
    setItems(undefined);
    load().then(data => { if (!ignore) setItems(data); })
      .catch(() => { if (!ignore) setError(true); });
    return () => { ignore = true; };
  }, [key, attempt]);
  return {
    items,
    fallback: error ? <Button type="link" onClick={() => retry(attempt + 1)}>暂时无法加载，点击重试</Button>
      : !items ? <Skeleton active paragraph={{ rows: 2 }} /> : null,
  };
}

interface Props {
  name: string;
  onOpenCalendar: (date: string) => void;
  onOpenRequests: (id?: string) => void;
  children: React.ReactNode;
}

export function Welcome({ name, children, onOpenCalendar, onOpenRequests }: Props) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 60000);
    return () => clearInterval(timer);
  }, []);
  const today = now.toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' });
  const hour = Number(clock.format(now).slice(0, 2));
  const agenda = useSummary<CalendarEventItem>(async () => {
    const res = await fetchCalendarEvents({ start_date: today, end_date: today });
    return res.events.slice().sort((a,b) => Date.parse(a.start_at) - Date.parse(b.start_at));
  }, today);
  const recent = useSummary<OARequestItem>(async () => {
    const res = await fetchMyRequests();
    return res.items.slice().sort((a,b) => Date.parse(b.created_at) - Date.parse(a.created_at)).slice(0,3);
  }, today);
  const upcoming = agenda.items?.filter(ev => Date.parse(ev.end_at) > now.getTime());
  const next = upcoming?.find(ev => ev.event_type === 'meeting');
  const when = next && (Date.parse(next.start_at) > now.getTime()
    ? '下一场会议在 ' + clock.format(new Date(next.start_at)) + ' 开始。' : '现在有会议正在进行。');
  const calendar = () => onOpenCalendar(today);

  return <>
    <section className="fp-hero">
      <h1>{hour < 6 ? '你好' : hour < 12 ? '早上好' : hour < 18 ? '下午好' : '晚上好'}，{name.split(/[（(]/)[0]}</h1>
      <p>{when ?? '今天想先处理哪件事？'}</p>
    </section>
    {children}
    <div className="fp-overview">
      <section>
        <div className="fp-line"><h2>今日日程</h2><Button type="link" onClick={calendar}>打开日历 <RightOutlined /></Button></div>
        <div className="fp-list">
          {agenda.fallback ?? (upcoming?.length ? upcoming.slice(0,3).map((ev,i) =>
            <button className="fp-entry" key={ev.id ?? i} onClick={calendar}>
              <b className="fp-num">{ev.event_type === 'leave' ? '全天' : clock.format(new Date(ev.start_at))}</b>
              <i className={`fp-stripe ${ev.event_type}`} />
              <span><strong>{ev.title}</strong><small>{ev.location || (ev.event_type === 'meeting' ? '会议' : '日程')} · {clock.format(new Date(ev.end_at))} 结束</small></span>
              <RightOutlined />
            </button>) : <p>今天没有更多日程</p>)}
        </div>
      </section>
      <section>
        <div className="fp-line"><h2>最近申请</h2><Button type="link" onClick={() => onOpenRequests()}>查看全部 <RightOutlined /></Button></div>
        <div className="fp-list">
          {recent.fallback ?? (recent.items?.length ? recent.items.map(req => {
            const leave = req.request_type === 'leave';
            const status = req.processing_status === 'blocked'
              ? { color: 'warning', label: '需处理' } : STATUS_TAG[req.status];
            return <button className="fp-entry" key={req.id} onClick={() => onOpenRequests(req.id)}>
              <span className={leave ? 'fp-tile' : 'fp-tile purple'}>{leave ? <CoffeeOutlined /> : <CarOutlined />}</span>
              <span><strong>{leave ? '年假申请' : (req.destination_city ?? '') + '出差申请'}</strong>
                <small>{req.start_date}{req.end_date !== req.start_date && ' 至 ' + req.end_date}</small>
              </span>
              <Tag color={status?.color}>{status?.label ?? req.status}</Tag>
            </button>;
          }) : <p>还没有申请记录</p>)}
        </div>
      </section>
    </div>
  </>;
}
