import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { FinanceForm, type FinanceKind } from './FinanceForm';
import type { BusinessRecord } from '../lib/api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(reply: (url: string, body: unknown) => unknown) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    const out = reply(url, body);
    return out instanceof Response ? out : new Response(JSON.stringify(out ?? { items: [] }));
  }));
  return calls;
}
const val = (el: HTMLElement) => (el as HTMLInputElement).value;
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部', status: 'active' }, { id: 'org0', code: 'OLD', name: '旧部', status: 'inactive' }], supplier: [], project: [], cost_center: [] };
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }, { data: { code: '6602', name: '管理费用', purpose: 'expense' } }, { data: { code: '2202', name: '应付账款', purpose: 'payable' } }, { data: { code: '222101', name: '进项税额', purpose: 'input_tax' } }];
const common = { base: '/b', masters, historicalMasters: masters, accounts, defaultBank: '1002' };
const saved = { id: 'n1', version: 1, kind: 'erp_business_manual_journal', data: {} };
const renderForm = (kind: FinanceKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<FinanceForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};
const reason = () => change(screen.getByLabelText('办理说明'), '月末办理');
const save = (label = '保存记录') => fireEvent.click(screen.getByRole('button', { name: label }));
const posted = (calls: { url: string; body: unknown }[]) => calls.filter((c) => c.body)[0] as { url: string; body: { fields: Record<string, unknown>; version: number } };

describe('FinanceForm · 手工凭证', () => {
  it('starts with two entries, hides control accounts and posts every entry with the references', async () => {
    const calls = mockApi(() => saved);
    const onSaved = renderForm('manual_journal');
    const lines = screen.getAllByRole('group', { name: /业务明细/ });
    expect(lines).toHaveLength(2);
    expect([...(within(lines[0]).getByLabelText('会计科目') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', '1002', '6602']);
    expect(val(within(lines[0]).getByLabelText('借方金额（元）'))).toBe('0.00');
    change(screen.getByLabelText('组织'), 'org1');
    change(within(lines[0]).getByLabelText('分录摘要'), '计提费用');
    change(within(lines[0]).getByLabelText('会计科目'), '6602');
    change(within(lines[0]).getByLabelText('借方金额（元）'), '100.00');
    change(within(lines[1]).getByLabelText('分录摘要'), '计提费用');
    change(within(lines[1]).getByLabelText('会计科目'), '1002');
    change(within(lines[1]).getByLabelText('贷方金额（元）'), '100.00');
    reason(); save();
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    const post = posted(calls);
    expect(post.url).toBe('/b/create/manual_journal');
    const refs = { organization: 'org1', supplier: null, project: null, cost_center: null };
    expect(post.body.fields).toMatchObject({ entries: [
      { account: '6602', summary: '计提费用', debit: '100.00', credit: '0.00', references: refs },
      { account: '1002', summary: '计提费用', debit: '0.00', credit: '100.00', references: refs }] });
  });

  it('edits a draft keeping entry ids and adds or removes entries', async () => {
    const calls = mockApi(() => saved);
    const row = rec('j1', 'manual_journal', { posting_date: '2026-04-30', entries: [
      { id: 'e1', account: '6602', summary: 'A', debit: '5.00', credit: '0.00', dimensions: { organization: { id: 'org1' } } },
      { id: 'e2', account: '1002', summary: 'A', debit: '0.00', credit: '5.00' }] }, 3);
    renderForm('manual_journal', { row });
    expect(val(screen.getByLabelText('组织'))).toBe('org1');
    fireEvent.click(screen.getByRole('button', { name: '增加明细' }));
    expect(screen.getAllByRole('group', { name: /业务明细/ })).toHaveLength(3);
    fireEvent.click(within(screen.getByRole('group', { name: '业务明细 3' })).getByRole('button', { name: '移除此明细' }));
    reason(); save('保存修改');
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/record/manual_journal/j1/actions/edit');
    expect(post.body.version).toBe(3);
    expect(post.body.fields).toMatchObject({ posting_date: '2026-04-30', entries: [{ id: 'e1' }, { id: 'e2' }] });
  });
});

describe('FinanceForm · 损益结转', () => {
  it('shows the equity account and closes the chosen month', async () => {
    const calls = mockApi(() => saved);
    renderForm('profit_close', { profitResult: '4103' });
    expect(screen.getByText('权益科目：4103')).toBeTruthy();
    expect(val(screen.getByLabelText('结转月份'))).toBe(new Date().toLocaleDateString('sv-SE').slice(0, 7));
    change(screen.getByLabelText('结转月份'), '2026-05');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toEqual({ month: '2026-05' });
  });

  it('says when the equity account is missing', () => {
    mockApi(() => saved);
    renderForm('profit_close');
    expect(screen.getByText('权益科目：尚未设置，请先由管理员创建权益科目并设置业务用途')).toBeTruthy();
  });
});

describe('FinanceForm · 费用入账与付款入账', () => {
  const source = { id: 'cl1', version: 4, code: 'BX-1', title: '差旅报销', claimant: '张三', approved: '300.00' };
  const basis = (reserved: boolean) => ({ source, lines: [{ key: 'k1', expense_on: '2026-05-02', category: '交通', merchant: '铁路', description: '车票' }],
    approved_amounts: [{ key: 'k1', amount: '300.00' }],
    budget_commitment: reserved ? { status: 'reserved', month: '2026-05', references: { organization: { id: 'org1' } } } : null,
    settlements: [{ id: 'st1', version: 2, direction: 'payment', reference: 'PAY-1', amount: '300.00' }, { id: 'st0', version: 1, direction: 'refund', reference: 'R-0', amount: '5.00', accounting_active: true }] });
  const api = (reserved = true) => mockApi((url) => {
    if (url === '/b/expense-sources?limit=100') return { items: [{ ...source, accounting_active: false }] };
    if (url.startsWith('/b/expense-sources?')) return { items: [{ id: 'cl2', code: 'BX-2', title: '办公', claimant: '李四', accounting_active: true }] };
    if (url === '/b/expense-sources/cl1') return basis(reserved);
    return saved;
  });

  it('requires reading the claim, then books it with the held budget references', async () => {
    const calls = api();
    renderForm('expense_accrual');
    const pick = await screen.findByLabelText('已核准的报销申请');
    reason();
    fireEvent.submit(document.getElementById('finance-document')!);
    expect((await screen.findByRole('alert')).textContent).toContain('请先读取当前报销原单与核准结果。');
    fireEvent.click(screen.getByRole('button', { name: '读取当前原单与核准结果' }));
    expect((await screen.findByRole('alert')).textContent).toContain('请选择已核准的报销申请。');
    change(pick, 'cl1');
    fireEvent.click(screen.getByRole('button', { name: '读取当前原单与核准结果' }));
    expect(await screen.findByText('BX-1 · 差旅报销')).toBeTruthy();
    expect(screen.getByText('原申请预算月份 2026-05；入账沿用原预算归属。')).toBeTruthy();
    expect(screen.getByRole('cell', { name: '车票' })).toBeTruthy();
    const org = screen.getByLabelText('组织') as HTMLSelectElement;
    expect(org.value).toBe('org1');
    expect(org.disabled).toBe(true);
    expect(screen.getByRole('option', { name: 'OLD · 旧部（历史资料）' })).toBeTruthy();
    save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/create/expense_accrual');
    expect(post.body.fields).toMatchObject({ source_id: 'cl1', source_version: 4, references: { organization: 'org1', supplier: null } });
  });

  it('finds more claims and drops the read result when the choice changes', async () => {
    api(false);
    renderForm('expense_accrual');
    const pick = await screen.findByLabelText('已核准的报销申请');
    change(pick, 'cl1');
    fireEvent.click(screen.getByRole('button', { name: '读取当前原单与核准结果' }));
    expect(await screen.findByText(/原申请预算尚未核对或未恢复/)).toBeTruthy();
    expect((screen.getByLabelText('组织') as HTMLSelectElement).disabled).toBe(false);
    change(screen.getByLabelText('查找报销原单'), 'BX-2');
    fireEvent.click(screen.getByRole('button', { name: '按编号或名称查找' }));
    expect(await screen.findByText('找到 1 份报销原单。')).toBeTruthy();
    expect(screen.getByRole('option', { name: 'BX-2 · 办公 · 李四（费用已入账）' })).toBeTruthy();
    change(pick, 'cl2');
    expect(screen.getByText('请选择报销申请，读取当前核准结果后再保存。')).toBeTruthy();
  });

  it('books a confirmed payment of the claim it was opened from', async () => {
    const calls = api();
    renderForm('expense_settlement', { claimId: 'cl1' });
    expect(await screen.findByText('BX-1 · 差旅报销')).toBeTruthy();
    expect(val(screen.getByLabelText('已核准的报销申请'))).toBe('cl1');
    const allocation = screen.getByLabelText('已确认的付款或退款归属') as HTMLSelectElement;
    expect([...allocation.options].map((o) => o.textContent)).toEqual(['请选择', '付款 · PAY-1 · 300.00 元']);
    expect(val(screen.getByLabelText('对应银行科目'))).toBe('1002');
    change(allocation, 'st1');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ source_id: 'st1', source_version: 2, bank_account: '1002' });
  });
});
