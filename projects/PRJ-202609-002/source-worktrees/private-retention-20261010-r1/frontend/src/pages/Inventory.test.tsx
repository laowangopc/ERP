import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Inventory, isLowStock } from './Inventory';

const stock = (id: string, quantity: string, minimum: string, extra: Record<string, unknown> = {}) => ({
  id, version: 1, quantity, count_pending: false,
  fields: { code: 'IT-' + id, title: '品目' + id, specification: '规格' + id, unit: '箱', location: '总仓', minimum, target: '50' },
  ...extra,
});

function mockFetch(pages: unknown[]) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url);
    return new Response(JSON.stringify(pages.shift() ?? { items: [], next: null, can_manage: false }), { status: 200 });
  }));
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.getElementById('page-actions')?.remove();
});

describe('Inventory', () => {
  it('flags low stock and pending counts, and offers manage actions to administrators', async () => {
    const actions = document.createElement('div');
    actions.id = 'page-actions';
    document.body.appendChild(actions);
    mockFetch([{ items: [stock('1', '3', '10'), stock('2', '30', '10', { count_pending: true })], next: null, can_manage: true }]);
    render(<Inventory />);
    expect(await screen.findByText('品目1')).toBeTruthy();
    expect(screen.getAllByText('低于最低库存').length).toBe(2); // metric label + row badge
    expect(screen.getAllByText('盘点结果待处理').length).toBe(2); // metric label + row badge
    const manage = screen.getAllByRole('button', { name: '维护资料与历史' })[0];
    expect(manage.getAttribute('data-inventory')).toBe('open');
    expect(actions.querySelector('[data-inventory="create"]')).toBeTruthy();
  });

  it('hides management for non-administrators and searches with a cursor-free first page', async () => {
    const calls = mockFetch([
      { items: [stock('1', '5', '0')], next: 'c1', can_manage: false },
      { items: [stock('9', '1', '0')], next: null, can_manage: false },
    ]);
    render(<Inventory />);
    expect(await screen.findByText('在采购验收中选择同单位品目')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '维护资料与历史' })).toBeNull();
    fireEvent.change(screen.getByPlaceholderText('例如：复印纸、IT-A4'), { target: { value: '纸' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(screen.getByText('品目9')).toBeTruthy());
    expect(calls[1]).toContain('q=%E7%BA%B8');
    expect(calls[1]).not.toContain('before=');
  });

  it('treats a zero minimum as "no threshold"', () => {
    expect(isLowStock(stock('1', '0', '0') as never)).toBe(false);
    expect(isLowStock(stock('1', '0.5', '1') as never)).toBe(true);
  });
});

describe('Inventory refresh', () => {
  it('reloads when a classic form reports a saved change for this page', async () => {
    const calls = mockFetch([
      { items: [stock('1', '5', '0')], next: null, can_manage: true },
      { items: [stock('1', '5', '0'), stock('2', '1', '0')], next: null, can_manage: true },
    ]);
    render(<Inventory />);
    expect(await screen.findByText('品目1')).toBeTruthy();
    document.dispatchEvent(new CustomEvent('erp:changed', { detail: { page: 'office-work' } }));  // other page: ignored
    document.dispatchEvent(new CustomEvent('erp:changed', { detail: { page: 'office-inventory' } }));
    expect(await screen.findByText('品目2')).toBeTruthy();
    expect(calls.length).toBe(2);
  });
});
