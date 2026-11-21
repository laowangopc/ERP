import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { BusinessDocuments, dateOf, money, recordState, titleOf, type BusinessDocumentsProps } from './BusinessDocuments';
import type { BusinessRecord } from '../lib/api';

const statusLabels = { draft: '草稿', approved: '已批准', posted: '已记账' };
const kindLabels = { order: '采购订单', sale_invoice: '销售发票登记', quotation: '供应商报价' };
const rec = (id: string, kind: string, data: Record<string, unknown>): BusinessRecord =>
  ({ id, kind: 'erp_business_' + kind, version: 1, data });

function mockFetch(pages: unknown[]) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url);
    return new Response(JSON.stringify(pages.shift() ?? { items: [], next: null }), { status: 200 });
  }));
  return calls;
}

const props = (extra: Partial<BusinessDocumentsProps> = {}): BusinessDocumentsProps => ({
  base: '/api/erp/office/business-core', tab: 'order', collection: '/procurement/orders', typed: true,
  kindLabels, statusLabels, ...extra,
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('business document helpers', () => {
  it('formats money and derives title, date and state like the classic list', () => {
    expect(money('1234567.5')).toBe('1,234,567.50');
    expect(money(undefined)).toBe('0.00');
    expect(titleOf(rec('1', 'order', { title: '办公椅' }), kindLabels)).toBe('办公椅');
    expect(titleOf(rec('1', 'order', {}), kindLabels)).toBe('采购订单');
    expect(dateOf(rec('1', 'order', { recorded_at: '2026-11-20T08:00:00Z' }))).toBe('2026-11-20');
    expect(dateOf(rec('1', 'order', {}))).toBe('—');
    expect(recordState(rec('1', 'sale_invoice', { status: 'posted' }), statusLabels)).toBe('已登记');
    expect(recordState(rec('1', 'order', { status: 'posted', accounting_effect: 'no_amount' }), statusLabels)).toBe('已办理');
    expect(recordState(rec('1', 'order', { status: 'mystery' }), statusLabels)).toBe('待核对');
  });
});

describe('BusinessDocuments', () => {
  it('lists typed records with open buttons for the classic drawer and report downloads', async () => {
    const calls = mockFetch([{ items: [rec('o-1', 'order', { code: 'PO-001', title: '办公椅', status: 'approved', order_date: '2026-11-01', totals: { total: '12800.5' } })], next: null }]);
    render(<BusinessDocuments {...props()} />);
    expect(await screen.findByText('PO-001')).toBeTruthy();
    expect(screen.getByText('12,800.50')).toBeTruthy();
    expect(screen.getByText('已批准', { selector: '.biz-state' }).getAttribute('data-state')).toBe('approved');
    const open = screen.getByRole('button', { name: '查看与办理' });
    expect(open.getAttribute('data-biz')).toBe('open');
    expect(open.getAttribute('data-id')).toBe('o-1');
    expect(screen.getByRole('link', { name: '下载Excel' }).getAttribute('href'))
      .toBe('/api/erp/office/business-core/procurement/orders/o-1/download/xlsx');
    expect(calls[0]).toBe('/api/erp/office/business-core/procurement/orders?q=&status=&limit=50');
  });

  it('searches by text and status, reports filters back, and pages with a cursor', async () => {
    const onFilters = vi.fn();
    const calls = mockFetch([
      { items: [rec('a', 'order', { code: 'A' })], next: 'cur-1' },
      { items: [rec('b', 'order', { code: 'B' })], next: null },
      { items: [rec('c', 'order', { code: 'C' })], next: null },
    ]);
    render(<BusinessDocuments {...props({ onFilters })} />);
    expect(await screen.findByText('A')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '加载更多' }));
    expect(await screen.findByText('B')).toBeTruthy();
    expect(calls[1]).toContain('before=cur-1');
    fireEvent.change(screen.getByLabelText('编号或名称'), { target: { value: '椅' } });
    fireEvent.change(screen.getByLabelText('办理状态'), { target: { value: 'draft' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(screen.getByText('C')).toBeTruthy());
    expect(calls.at(-1)).toContain('q=%E6%A4%85');
    expect(calls.at(-1)).toContain('status=draft');
    expect(calls.at(-1)).not.toContain('before=');
    expect(onFilters).toHaveBeenLastCalledWith({ query: '椅', status: 'draft' });
  });

  it('keeps filters from the classic module, applies the award default status, and shows the note', async () => {
    const calls = mockFetch([{ items: [], next: null }]);
    render(<BusinessDocuments {...props({ tab: 'award', collection: '/documents/quotation', typed: false,
      defaultStatus: 'approved', initialQuery: '纸', note: '这里列出已批准的供应商报价。' })} />);
    expect(await screen.findByText('暂无符合条件的记录。')).toBeTruthy();
    expect(calls[0]).toContain('q=%E7%BA%B8');
    expect(calls[0]).toContain('status=approved');
    expect((screen.getByLabelText('编号或名称') as HTMLInputElement).value).toBe('纸');
    expect(screen.getByText('这里列出已批准的供应商报价。')).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('shows a Chinese error with retry when the list cannot be read', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: '业务资料暂不可读取。' }), { status: 503 })));
    render(<BusinessDocuments {...props()} />);
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText('业务资料暂不可读取。')).toBeTruthy();
    expect(screen.getByRole('button', { name: '重新读取' })).toBeTruthy();
  });
});
