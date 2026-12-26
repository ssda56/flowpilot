import { useState, type ReactNode } from 'react';
import { Button, Popover, Segmented } from 'antd';
import type { CalendarEventItem } from '../types';

interface Props {
  days: string[];
  events: CalendarEventItem[];
  actions: (event: CalendarEventItem) => ReactNode;
  privateView: boolean;
}

const hhmm = (minute: number) =>
  [Math.floor(minute / 60), minute % 60].map(v => String(v).padStart(2,'0')).join(':');

function layout(day: string, events: CalendarEventItem[]) {
  const midnight = Date.parse(day + 'T00:00:00+08:00');
  const blocks = events.map(event => ({
    event,
    start: Math.max(0, (Date.parse(event.start_at) - midnight) / 60000),
    end: Math.min(1440, (Date.parse(event.end_at) - midnight) / 60000),
    column: 0, width: 1,
  })).filter(b => b.start < b.end).sort((a,b) => a.start - b.start);
  const timed = blocks.filter(b => b.event.event_type !== 'leave' && b.end - b.start < 1440);
  const allDay = blocks.filter(b => !timed.includes(b));
  // Split each connected set of overlapping intervals into non-overlapping lanes.
  let group: typeof timed = [];
  let ends: number[] = [];
  for (const b of timed) {
    if (ends.every(end => end <= b.start)) { group = []; ends = []; }
    const free = ends.findIndex(end => end <= b.start);
    b.column = free === -1 ? ends.length : free;
    ends[b.column] = b.end;
    group.push(b);
    for (const item of group) item.width = ends.length;
  }
  return { day, timed, allDay };
}

export function WeekView({ days, events, actions, privateView }: Props) {
  const [focused, setFocused] = useState('');
  const [workweek, setWorkweek] = useState(false);
  const visible = days.filter(day => !workweek || ![0,6].includes(new Date(day).getUTCDay()));
  const columns = visible.map(day => layout(day, events));
  const timed = columns.flatMap(c => c.timed);
  const from = Math.floor(Math.min(540,...timed.map(b => b.start))/60);
  const until = Math.ceil(Math.max(1080,...timed.map(b => b.end))/60);
  const current = columns.find(c => c.day === focused) ?? columns[0];
  const label = (day: string) => '周' + '日一二三四五六'[new Date(day).getUTCDay()];
  const agenda = [...current.allDay,...current.timed];
  return <div data-testid="calendar-week-grid">
    <div className="fp-line fp-calendar-tools">
      <span className="fp-caption">北京时间 · 按日程起止时间显示</span>
      <Segmented options={['全周','工作日']} value={workweek ? '工作日' : '全周'}
        onChange={v => setWorkweek(v === '工作日')} />
    </div>
    {privateView ? <p>对方未共享日程</p> : <>
      <div className="fp-week-scroll">
        <div className="fp-week" style={{gridTemplateColumns: `52px repeat(${columns.length}, minmax(108px, 1fr))`}}>
          <div className="fp-date">日期</div>
          {columns.map(({day}) => <div className="fp-date" key={day}>{label(day)}　{day.slice(5)}</div>)}
          <div className="fp-date">全天</div>
          {columns.map(({day,allDay}) => <div key={day} className="fp-all">{allDay.map(({event},i) =>
            <div key={i} className={`fp-event ${event.event_type}`}>{event.title}{actions(event)}</div>)}</div>)}
          <div className="fp-hours">{Array.from({length:until-from},(_,i) =>
            <div key={i}>{hhmm((from+i)*60)}</div>)}</div>
          {columns.map(({day,timed}) => <div key={day} className="fp-track">
            {timed.map(({event,start,end,column,width},i) => {
              const range = hhmm(Math.floor(start)) + ' – ' + hhmm(Math.floor(end));
              return <Popover key={i} trigger="click" title={event.title}
                content={<div>{day}　{range}<p>{event.location}</p>{actions(event)}</div>}>
                <button className={`fp-event ${event.event_type}`} aria-label={event.title + ' ' + range}
                  style={{ top: start-from*60, height: Math.max(14,end-start-1),
                    left: column*100/width+'%', width:100/width+'%' }}>
                  <strong>{event.title}</strong><br />{range}
                </button>
              </Popover>;
            })}
          </div>)}
        </div>
      </div>
      <div className="fp-agenda">
        <div className="fp-days">{visible.map(day => <Button key={day} size="small"
          type={current.day===day?'primary':'text'} onClick={() => setFocused(day)}>
          {label(day)} {day.slice(-2)}
        </Button>)}</div>
        {!agenda.length && <p>当天暂无日程</p>}
        {agenda.map(({event,start,end},i) => <div key={i} className={`fp-event ${event.event_type}`}>
          {hhmm(Math.floor(start))} – {hhmm(Math.floor(end))}　{event.title}
          <div>{actions(event)}</div></div>)}
      </div>
    </>}
  </div>;
}
