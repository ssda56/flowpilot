import type { HealthResponse } from '../types';

let csrfToken = '';

export function setCsrfToken(token: string): void {
  csrfToken = token;
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has('Content-Type') && init.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (csrfToken && init.method && init.method.toUpperCase() !== 'GET') {
    headers.set('X-CSRF-Token', csrfToken);
  }
  const resp = await fetch(`/api${path}`, {
    ...init,
    credentials: 'include',
    headers,
  });
  if (!resp.ok) {
    throw new Error(`API ${resp.status}: ${await resp.text()}`);
  }
  return (await resp.json()) as T;
}

export function fetchHealth(): Promise<HealthResponse> {
  return apiFetch<HealthResponse>('/health');
}
