import { afterEach, describe, expect, it, vi } from 'vitest';
import { csrfToken, request } from './api';

afterEach(() => { vi.unstubAllGlobals(); delete (globalThis as { state?: unknown }).state; });

describe('csrfToken', () => {
  it('reads the classic global `state` binding (not only window.state)', () => {
    (globalThis as { state?: unknown }).state = { csrf: 'token-1', page: 'x', navigationGeneration: 0 };
    expect(csrfToken()).toBe('token-1');
  });

  it('sends the token on writes', async () => {
    (globalThis as { state?: unknown }).state = { csrf: 'token-2', page: 'x', navigationGeneration: 0 };
    const fetchMock = vi.fn(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    await request('/api/x', { body: { a: 1 } });
    const init = (fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect((init.headers as Record<string, string>)['X-CSRF-Token']).toBe('token-2');
    expect(init.method).toBe('POST');
  });
});
