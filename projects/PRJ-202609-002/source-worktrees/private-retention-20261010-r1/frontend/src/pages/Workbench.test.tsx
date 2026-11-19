import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Workbench } from './Workbench';

const item = (id: string, overrides: Record<string, unknown> = {}) => ({
  id, version: 1,
  data: {
    title: '工作项' + id, domain: 'finance', status: 'pending', priority: 'high', due_date: '2000-01-01',
    source: 'x', office_owner: { display_name: '测试人' }, links: {}, ...overrides,
  },
});

function mockFetch(pages: Array<{ items: unknown[]; next: string | null }>, status = 200) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url);
    const body = status === 200 ? pages.shift() ?? { items: [], next: null } : { detail: '没有权限查看工作项。' };
    return new Response(JSON.stringify(body), { status });
  }));
  return calls;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Workbench', () => {
  it('shows KPIs, overdue state and delegates detail to the legacy drawer', async () => {
    mockFetch([{ items: [item('1'), item('2', { status: 'completed', due_date: null })], next: null }]);
    render(<Workbench />);
    expect(await screen.findByText('工作项1')).toBeTruthy();
    expect(screen.getByText(/已逾期 · 2000-01-01/)).toBeTruthy();
    const open = screen.getAllByRole('button', { name: '查看与跟进' })[0];
    expect(open.getAttribute('data-ow')).toBe('open');
    expect(open.getAttribute('data-id')).toBe('1');
    const kpi = screen.getByText('已完成').parentElement!;
    expect(kpi.querySelector('strong')!.textContent).toBe('1');
  });

  it('searches and pages without duplicating requests', async () => {
    const calls = mockFetch([
      { items: [item('1')], next: 'cursor-1' },
      { items: [item('2')], next: null },
      { items: [item('3')], next: null },
    ]);
    render(<Workbench />);
    fireEvent.click(await screen.findByRole('button', { name: '加载更多' }));
    expect(await screen.findByText('工作项2')).toBeTruthy();
    expect(calls[1]).toContain('before=cursor-1');
    fireEvent.change(screen.getByPlaceholderText('按名称查找'), { target: { value: '报销' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(screen.getByText('工作项3')).toBeTruthy());
    expect(calls[2]).toContain('q=%E6%8A%A5%E9%94%80');
  });

  it('shows the server message on errors and retries', async () => {
    mockFetch([], 403);
    render(<Workbench />);
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText('没有权限查看工作项。')).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新读取' })).toBeTruthy();
  });
});
