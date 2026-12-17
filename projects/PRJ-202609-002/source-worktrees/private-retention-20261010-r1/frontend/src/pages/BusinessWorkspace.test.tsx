import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { BusinessWorkspace, resolveTab, visibleGroups, visibleKeys, type BusinessMemory } from './BusinessWorkspace';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(reply: (url: string) => unknown) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url);
    const out = reply(url);
    return out instanceof Response ? out : new Response(JSON.stringify(out ?? { items: [] }));
  }));
  return calls;
}
const labels: Record<string, string> = { overview: '经营核对', requisition: '采购需求', quotation: '供应商报价', award: '按报价生成订单', order: '采购订单', payroll_native: '工资资料与核准',
  account: '会计科目', period: '会计月份', receipt: '收货入库' };
const memory: BusinessMemory = { query: 'old', status: 'draft', dateFrom: '', dateTo: '', filters: {}, inventory: { as_of: '', item_id: '', warehouse_id: '', lot_id: '' } };
const book = [{ data: { company_name: '示例公司', accounts: {} } }];
const staff = { roles: ['OPERATOR'], payroll_access: false, book, historical_masters: { organization: [], supplier: [], project: [], cost_center: [] }, items: [], warehouses: [] };
const show = (props: Record<string, unknown> = {}) => {
  const onTab = vi.fn(), onMemory = vi.fn(), onProfile = vi.fn();
  render(<BusinessWorkspace base="/b" tab="overview" labels={labels} statusLabels={{}} memory={memory} onTab={onTab} onMemory={onMemory} onProfile={onProfile} {...props} />);
  return { onTab, onMemory, onProfile };
};

describe('visible tabs', () => {
  it('limits business users to their own request kinds', () => {
    expect(visibleKeys(false, false)).toEqual(['requisition', 'quotation', 'order', 'order_change', 'sale_order_change', 'receipt', 'sale_quotation', 'sale_order', 'sale_delivery']);
    expect(visibleGroups({ roles: ['BUSINESS_USER'] }).map((g) => g.id)).toEqual(['procurement', 'sales']);
  });

  it('gives staff every group and adds 工资资料 only with payroll access', () => {
    expect(visibleGroups(staff).map((g) => g.id)).toEqual(['procurement', 'inventory', 'finance', 'sales', 'payroll', 'setup']);
    expect(visibleKeys(true, false)).not.toContain('payroll_native');
    expect(visibleKeys(true, true)[1]).toBe('native_obligations');
    expect(visibleKeys(true, true)).toContain('payroll_native');
  });

  it('falls back to the first visible tab', () => {
    expect(resolveTab({ roles: ['BUSINESS_USER'] }, 'overview')).toBe('requisition');
    expect(resolveTab(staff, 'period')).toBe('period');
  });
});

describe('BusinessWorkspace', () => {
  it('asks for the book first when none is set up', async () => {
    mockApi(() => ({ ...staff, book: [] }));
    const { onTab, onProfile } = show();
    expect(await screen.findByText('先核对公司与会计资料')).toBeTruthy();
    expect(onProfile).toHaveBeenCalled();
    expect(onTab).not.toHaveBeenCalled();
  });

  it('shows the company, groups and tabs, and switches tab with a fresh list', async () => {
    const calls = mockApi((url) => (url === '/b/profile' ? staff : { items: [] }));
    const { onTab, onMemory } = show({ tab: 'order' });
    expect(await screen.findByText('示例公司 · 人民币')).toBeTruthy();
    await waitFor(() => expect(onTab).toHaveBeenCalledWith('order', expect.objectContaining({ roles: ['OPERATOR'] })));
    expect(screen.getByRole('button', { name: /采购到付款/ }).getAttribute('aria-pressed')).toBe('true');
    // The list starts from the remembered search.
    await waitFor(() => expect(calls.some((u) => u.startsWith('/b/procurement/orders?') && u.includes('q=old') && u.includes('status=draft'))).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: '按报价生成订单' }));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('award', expect.anything()));
    expect(onMemory).toHaveBeenCalledWith({ query: '', status: '' });
    await waitFor(() => expect(calls.some((u) => u.startsWith('/b/documents/quotation?') && u.includes('status=approved'))).toBe(true));
    expect(screen.getByText(/打开报价后使用“按报价生成订单”/)).toBeTruthy();
  });

  it('opens a group at its usual first tab', async () => {
    mockApi((url) => (url === '/b/profile' ? staff : { items: [] }));
    const { onTab } = show({ tab: 'order' });
    fireEvent.click(await screen.findByRole('button', { name: /账套与资料/ }));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('account', expect.anything()));
    expect(screen.getByRole('button', { name: '会计月份' })).toBeTruthy();
  });

  it('uses the profile the host already read', async () => {
    const calls = mockApi(() => ({ items: [] }));
    show({ tab: 'requisition', profile: staff });
    expect(screen.getByText('示例公司 · 人民币')).toBeTruthy();
    await waitFor(() => expect(calls.length).toBeGreaterThan(0));
    expect(calls).not.toContain('/b/profile');
  });

  it('does not offer 工资资料 without payroll access and falls back to the first tab', async () => {
    mockApi(() => ({ items: [] }));
    show({ tab: 'payroll_native', profile: { ...staff, payroll_access: false } });
    // Without payroll access the tab is not offered, so the request falls back to the first tab.
    expect(screen.queryByRole('button', { name: '工资资料与核准' })).toBeNull();
    expect(screen.getByRole('button', { name: /采购到付款/ }).getAttribute('aria-pressed')).toBe('true');
  });

  it('reports a profile that cannot be read', async () => {
    mockApi(() => new Response(JSON.stringify({ detail: '登录已过期。' }), { status: 401 }));
    show();
    expect((await screen.findByRole('alert')).textContent).toContain('登录已过期。');
    expect(screen.getByText('业务资料暂时无法读取，请刷新重试。')).toBeTruthy();
  });
});
