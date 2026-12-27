import { useEffect, useMemo, useState } from 'react';
import { fetchDirectoryUsers } from './api/client';
import type { DirectoryUser } from './types';

export function businessToday() {
  return new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' });
}

export function addDaysIso(day: string, delta: number) {
  const date = new Date(day);
  date.setUTCDate(date.getUTCDate() + delta);
  return date.toISOString().slice(0, 10);
}

// Only demo accounts use the seeded calendar and repeatable portfolio cases.
export function workbenchDates(demo: boolean, today = businessToday()) {
  const tomorrow = addDaysIso(today, 1);
  const weekday = new Date(tomorrow).getUTCDay();
  const next = addDaysIso(tomorrow, weekday === 6 ? 2 : weekday === 0 ? 1 : 0);
  const leave = demo ? '2027-05-10' : next;
  const meeting = demo ? '2027-05-18' : next;
  const trip = demo ? '2027-06-08' : next;
  const leaveEnd = addDaysIso(leave, 2);
  return {
    year: Number((demo ? leave : today).slice(0, 4)),
    calendar: demo ? leave : today,
    leave, leaveEnd: leaveEnd.slice(0, 4) === leave.slice(0, 4) ? leaveEnd : leave.slice(0, 4) + '-12-31',
    meeting, meetingEnd: addDaysIso(meeting, 2),
    trip, tripEnd: addDaysIso(trip, 2),
  };
}

export function useParticipants(userId: string, demo: boolean) {
  const [directory, setDirectory] = useState<DirectoryUser[]>([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let ignore = false;
    setLoading(true);
    fetchDirectoryUsers().then(res => {
      if (!ignore) setDirectory(res.items);
    }).catch(() => { if (!ignore) setDirectory([]); }).finally(() => { if (!ignore) setLoading(false); });
    return () => { ignore = true; };
  }, [userId]);
  const colleague = directory.find(person => person.id !== userId)?.id;
  const participants = useMemo(
    () => demo && colleague ? [userId, colleague] : [userId],
    [userId, colleague, demo],
  );
  return { directory, participants, colleague, loading };
}
