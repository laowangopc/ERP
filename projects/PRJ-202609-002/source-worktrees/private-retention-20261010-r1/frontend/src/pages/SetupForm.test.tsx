import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SetupForm, type SetupKind } from './SetupForm';
import type { BusinessRecord } from '../lib/api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(reply: (url: string, body: unknown) => unknown) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    const out = reply(url, body);
    return out instanceof Response ? out : new Response(JSON.stringify(out ?? {}));
  }));
  return calls;
}
const val = (el: HTMLElement) => (el as HTMLInputElement).value;
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const saved = { id: 'n1', version: 1, kind: 'erp_business_item', data: {} };
const purposes = [{ purpose: 'bank', name: '银行科目' }, { purpose: 'expense', name: '费用科目' }];
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }, { data: { code: '100201', name: '工行', purpose: 'bank' } }, { data: { code: '6602', name: '管理费用', purpose: 'expense' } }];
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部', status: 'active' }, { id: 'org0', code: 'OLD', name: '旧部', status: 'inactive' }], supplier: [], project: [], cost_center: [] };
const renderForm = (kind: SetupKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<SetupForm base="/b" kind={kind} kindLabel="表单" accountPurposes={purposes} accounts={accounts} historicalMasters={masters} onSaved={onSaved} {...extra} />);
  return onSaved;
};
const reason = () => change(screen.getByLabelText('办理说明'), '初始设置');
const save = (label = '保存记录') => fireEvent.click(screen.getByRole('button', { name: label }));
const posted = (calls: { url: string; body: unknown }[]) => calls.filter((c) => c.body)[0] as { url: string; body: { fields: Record<string, unknown>; version: number } };

describe('SetupForm · 账套', () => {
  it('sets up the book in RMB once confirmed', async () => {
    const calls = mockApi(() => saved);
    const onSaved = renderForm('book');
    expect(val(screen.getByLabelText('会计年度'))).toBe(new Date().toLocaleDateString('sv-SE').slice(0, 4));
    change(screen.getByLabelText('公司名称'), '示例公司');
    fireEvent.click(screen.getByLabelText('我已核对本公司的账套设置'));
    reason(); save();
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    const post = posted(calls);
    expect(post.url).toBe('/b/create/book');
    expect(post.body.fields).toEqual({ company_name: '示例公司', year: Number(new Date().toLocaleDateString('sv-SE').slice(0, 4)), currency: 'CNY', confirmed: true });
  });

  it('opens a new accounting year through the book command', async () => {
    const calls = mockApi(() => saved);
    renderForm('open_year');
    change(screen.getByLabelText('新开会计年度'), '2027');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).url).toBe('/b/book/open_year');
    expect(posted(calls).body.fields).toEqual({ year: 2027 });
  });

  it('maps purposes to accounts, requiring only those already mapped', async () => {
    const calls = mockApi(() => saved);
    renderForm('account_mapping', { bookAccounts: { bank: '1002' } });
    const bank = screen.getByLabelText('银行科目') as HTMLSelectElement;
    expect(bank.value).toBe('1002');
    expect(bank.required).toBe(true);
    expect((screen.getByLabelText('费用科目') as HTMLSelectElement).required).toBe(false);
    expect([...bank.options].map((o) => o.value)).toEqual(['', '1002', '100201']);
    change(bank, '100201');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).url).toBe('/b/book/account_mapping');
    expect(posted(calls).body.fields).toEqual({ bank: '100201' });
  });

  it('saves a report for the overview range, keeping only chosen filters', async () => {
    const calls = mockApi(() => saved);
    renderForm('report', { dateFrom: '2026-01-01', dateTo: '2026-03-31', filters: { organization: 'org0' } });
    expect(val(screen.getByLabelText('开始日期'))).toBe('2026-01-01');
    expect(val(screen.getByLabelText('组织'))).toBe('org0');
    expect(screen.getByRole('option', { name: 'OLD · 旧部（历史资料）' })).toBeTruthy();
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).url).toBe('/b/book/report');
    expect(posted(calls).body.fields).toEqual({ date_from: '2026-01-01', date_to: '2026-03-31', filters: { organization: 'org0' } });
  });
});

describe('SetupForm · 基础资料', () => {
  it('creates an item with code and unit', async () => {
    const calls = mockApi(() => saved);
    renderForm('item');
    change(screen.getByLabelText('编号'), 'IT-1');
    change(screen.getByLabelText('名称'), '复印纸');
    change(screen.getByLabelText('计量单位'), '箱');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).url).toBe('/b/create/item');
    expect(posted(calls).body.fields).toEqual({ name: '复印纸', code: 'IT-1', specification: '', unit: '箱' });
  });

  it('edits an item: name, status and specification only', async () => {
    const calls = mockApi(() => saved);
    renderForm('item', { row: rec('i1', 'item', { code: 'IT-1', name: '复印纸', unit: '箱', status: 'active', specification: 'A4' }, 2) });
    expect(screen.queryByLabelText('编号')).toBeNull();
    expect(screen.queryByLabelText('计量单位')).toBeNull();
    change(screen.getByLabelText('启用状态'), 'inactive');
    reason(); save('保存修改');
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).url).toBe('/b/record/item/i1/actions/edit');
    expect(posted(calls).body.version).toBe(2);
    expect(posted(calls).body.fields).toEqual({ name: '复印纸', status: 'inactive', specification: 'A4' });
  });

  it('creates an account with category and purpose, and a warehouse with location', async () => {
    const calls = mockApi(() => saved);
    renderForm('account');
    change(screen.getByLabelText('编号'), '6603');
    change(screen.getByLabelText('名称'), '财务费用');
    change(screen.getByLabelText('科目类别'), 'expense');
    change(screen.getByLabelText('业务用途'), 'expense');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toEqual({ name: '财务费用', code: '6603', category: 'expense', purpose: 'expense' });
    cleanup();
    const more = mockApi(() => saved);
    renderForm('warehouse', { row: rec('w1', 'warehouse', { code: 'W-1', name: '主仓', status: 'active', location: '一楼' }) });
    expect(val(screen.getByLabelText('位置'))).toBe('一楼');
    reason(); save('保存修改');
    await waitFor(() => expect(posted(more)).toBeTruthy());
    expect(posted(more).body.fields).toEqual({ name: '主仓', status: 'active', location: '一楼' });
  });

  it('shows the server refusal inline', async () => {
    mockApi(() => new Response(JSON.stringify({ detail: '编号已存在。' }), { status: 409 }));
    renderForm('customer');
    change(screen.getByLabelText('编号'), 'C-1');
    change(screen.getByLabelText('名称'), '客户甲');
    reason(); save();
    expect((await screen.findByRole('alert')).textContent).toContain('编号已存在。');
  });
});
