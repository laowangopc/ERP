import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { CashAccountingForm, CashBody } from './CashAccountingForm';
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
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const accounts = [
  { data: { code: '1002', name: '银行存款', purpose: 'bank' } },
  { data: { code: '6601', name: '办公费', purpose: 'expense' } },
  { data: { code: '2202', name: '应付账款', purpose: 'payable' } },
  { data: { code: '1221', name: '员工借款', purpose: 'employee_advance_receivable' } },
];
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部' }], supplier: [], project: [], cost_center: [] };
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const choices = { items: [
  { id: 'c1', reference: 'BK-1', direction: 'payment', party: '供应商甲', amount: '300.00', company_assigned: true },
  { id: 'c2', reference: 'BK-2', direction: 'receipt', party: '客户乙', amount: '80.00', company_assigned: true },
  { id: 'c3', reference: 'BK-3', direction: 'payment', party: '张三', amount: '50.00', company_assigned: false },
] };
const source = (id = 'c1', parent_id: string | null = null) => ({
  source: { id, version: 3, reference: 'BK-1', direction: parent_id ? 'refund_in' : 'payment', party: '供应商甲', amount: '300.00', parent_id },
  available: '250.00', allocations: [{ id: 'al1', purchase_code: 'PAY-1', unlinked: '100.00' }],
});
const saved = { id: 'n1', version: 1, kind: 'erp_business_native_cash_journal', data: {} };
const props = { base: '/b', accounts, masters, kindLabels: { manual_journal: '普通记账凭证' }, onSaved: () => {} };

describe('CashAccountingForm', () => {
  it('classifies a read source into lines and keeps the key for an unchanged retry', async () => {
    let refuse = true;
    const calls = mockApi((url, body) => {
      if (body) return refuse ? new Response(JSON.stringify({ detail: '原资金版本已变化' }), { status: 409 }) : saved;
      if (url.endsWith('/cash-sources/c1')) return source();
      if (url.includes('/cash-sources?')) return choices;
      return undefined;
    });
    const onSaved = vi.fn();
    render(<CashAccountingForm {...props} kind="native_cash_journal" sourceId="c1" kindLabel="原资金分类入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '原资金分类入账' });
    expect(await within(form).findByText('BK-1 · 付款 · 供应商甲 · 原金额 300.00 元 · 未分配可用 250.00 元。')).toBeTruthy();
    const account = within(form).getByLabelText('分类科目') as HTMLSelectElement;
    expect([...account.options].map((o) => o.value)).toEqual(['', '6601']);
    change(account, '6601');
    change(within(form).getByLabelText('本次金额（元）'), '250');
    change(within(form).getByLabelText('分类说明'), '办公用品');
    change(within(form).getByLabelText('组织'), 'org1');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('资金对方与业务对应依据'), '供应商甲提供办公用品');
    change(within(form).getByLabelText('本次办理原因'), '补登记原资金分类');
    fireEvent.click(within(form).getByRole('button', { name: '保存待审批草稿' }));
    expect(await within(form).findByText('原资金版本已变化')).toBeTruthy();
    refuse = false;
    fireEvent.click(within(form).getByRole('button', { name: '保存待审批草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const posts = calls.filter((c) => c.body) as { url: string; body: { key: string } }[];
    expect(posts[1].body.key).toBe(posts[0].body.key);
    expect(posts[1].url).toBe('/b/create/native_cash_journal');
    expect(posts[1].body).toMatchObject({ version: 0, reason: '补登记原资金分类', fields: {
      source_id: 'c1', source_version: 3, bank_account: '1002', refund_of: null, party_relation: '供应商甲提供办公用品',
      references: { organization: 'org1', supplier: null, project: null, cost_center: null },
      lines: [{ account: '6601', amount: '250', summary: '办公用品' }],
    } });
  });

  it('uses a new key once the form changes', async () => {
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '拒绝' }), { status: 409 });
      if (url.endsWith('/cash-sources/c1')) return source();
      return choices;
    });
    render(<CashAccountingForm {...props} kind="native_cash_journal" sourceId="c1" kindLabel="原资金分类入账" />);
    const form = await screen.findByRole('form', { name: '原资金分类入账' });
    await within(form).findByText(/未分配可用 250.00 元/);
    fireEvent.submit(form);
    await within(form).findByText('拒绝');
    change(within(form).getByLabelText('本次办理原因'), '改写后的办理原因');
    fireEvent.submit(form);
    await waitFor(() => expect(calls.filter((c) => c.body)).toHaveLength(2));
    const [a, b] = calls.filter((c) => c.body) as { body: { key: string } }[];
    expect(b.body.key).not.toBe(a.body.key);
  });

  it('classifies a refund against the original lines without references', async () => {
    const parent = rec('j1', 'manual_journal', { code: 'MJ-1', total: '300.00', cash_slots: [{ id: 's1', summary: '办公用品', account: '6601', amount: '300.00' }] });
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/cash-sources/c9')) return source('c9', 'c1');
      if (url.endsWith('/cash-parents/c1')) return { items: [parent] };
      return choices;
    });
    const onSaved = vi.fn();
    render(<CashAccountingForm {...props} kind="native_cash_journal" sourceId="c9" kindLabel="原资金分类入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '原资金分类入账' });
    const refundOf = await within(form).findByLabelText('退款对应原分类或关联') as HTMLSelectElement;
    await waitFor(() => expect(refundOf.closest('label')!.hidden).toBe(false));
    expect(form.querySelector('#cash-classification-refs')!.hasAttribute('hidden')).toBe(true);
    expect(within(form).getByRole('option', { name: 'MJ-1 · 普通记账凭证 · 300.00 元' })).toBeTruthy();
    change(refundOf, 'j1');
    change(within(form).getByLabelText('退款对应原分类'), 's1');
    change(within(form).getByLabelText('本次金额（元）'), '50');
    change(within(form).getByLabelText('分类说明'), '退回部分');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('资金对方与业务对应依据'), '供应商甲退回部分款');
    change(within(form).getByLabelText('本次办理原因'), '登记原付款收回');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { source_id: 'c9', refund_of: 'j1', references: {},
      lines: [{ parent_line_id: 's1', amount: '50', summary: '退回部分' }] } });
  });

  it('funds an approved employee advance from company payments only', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/cash-sources/c1')) return source();
      return choices;
    });
    const onSaved = vi.fn();
    render(<CashAccountingForm {...props} kind="native_cash_journal" kindLabel="原资金分类入账" onSaved={onSaved}
      employeeAdvance={{ code: 'EA-1', available: '300.00', request_id: 'r1', approved_version: 2 }} />);
    const form = await screen.findByRole('form', { name: '原资金分类入账' });
    expect(within(form).getByText('批准申请 EA-1 · 本申请尚可关联 300.00 元。员工发放单列借款应收科目，原款及付款对方须与申请员工对应。')).toBeTruthy();
    const pick = within(form).getByLabelText('已确认原资金') as HTMLSelectElement;
    expect([...pick.options].map((o) => o.value)).toEqual(['', 'c1']);
    expect(within(form).queryByRole('button', { name: '添加分类明细' })).toBeNull();
    expect(within(form).queryByRole('button', { name: '移除此明细' })).toBeNull();
    change(pick, 'c1');
    expect(within(form).getByText('来源已更换，请重新读取。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取原资金' }));
    await within(form).findByText(/未分配可用 250.00 元/);
    expect([...(within(form).getByLabelText('分类科目') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', '1221']);
    change(within(form).getByLabelText('分类科目'), '1221');
    change(within(form).getByLabelText('本次金额（元）'), '300');
    change(within(form).getByLabelText('分类说明'), '借款发放');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('资金对方与业务对应依据'), '付款对方为申请员工');
    change(within(form).getByLabelText('本次办理原因'), '登记员工借款发放');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { employee_advance_request_id: 'r1', employee_advance_approved_version: 2,
      lines: [{ account: '1221', amount: '300' }] } });
  });

  it('refuses to save before the chosen source is read', async () => {
    const calls = mockApi(() => choices);
    render(<CashAccountingForm {...props} kind="native_cash_journal" kindLabel="原资金分类入账" />);
    const form = await screen.findByRole('form', { name: '原资金分类入账' });
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取当前选择的原资金。')).toBeTruthy();
    expect(calls.some((c) => c.body)).toBe(false);
  });

  it('links a source to an already posted document found by code', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/cash-sources/c1')) return source();
      if (url.includes('/documents/payment?')) return { items: [rec('p1', 'payment', { code: 'PAY-1', posting_date: '2026-11-01', bank_reference: 'BR-1' })] };
      return choices;
    });
    const onSaved = vi.fn();
    render(<CashAccountingForm {...props} kind="native_cash_link" sourceId="c1" kindLabel="原资金关联已有入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '原资金关联已有入账' });
    await within(form).findByRole('option', { name: 'PAY-1 · 尚未关联 100.00 元' });
    expect(within(form).queryByLabelText('分类科目')).toBeNull();
    change(within(form).getByLabelText('查找原单编号'), 'PAY-1');
    fireEvent.click(within(form).getByRole('button', { name: '查询已有入账' }));
    expect(await within(form).findByText('找到 1 项，保存时核对银行方向、完整金额和原单关系。')).toBeTruthy();
    expect(calls.some((c) => c.url.startsWith('/b/documents/payment?') && c.url.includes('status=posted'))).toBe(true);
    change(within(form).getByLabelText('对应已入账原单'), 'p1');
    change(within(form).getByLabelText('原采购资金分配（如适用）'), 'al1');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('资金对方与业务对应依据'), '同一供应商同一付款');
    change(within(form).getByLabelText('本次办理原因'), '关联已登记付款单');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/native_cash_link');
    expect(post.body).toMatchObject({ fields: { source_id: 'c1', target_document_id: 'p1', native_purchase_allocation_id: 'al1' } });
    expect((post.body as { fields: object }).fields).not.toHaveProperty('lines');
  });
});

describe('CashBody', () => {
  const row = rec('n1', 'native_cash_journal', {
    employee_advance_request_id: 'r1', employee_advance_request_code: 'EA-1', direction: 'payment', native_party: '张三', native_occurred_on: '2026-11-02',
    party_relation: '付款对方为申请员工', coverage: 'unallocated', private_originals_policy: 'payroll_admin',
    cash_slots: [{ id: 's1', summary: '借款发放', account: '1221', amount: '300', counter_debit: true, references: { organization: { name: '总部' } } }],
    native_originals: [{ id: 'f1', filename: '回单.pdf', reason: '银行回单' }],
  });

  it('opens the advance request and hides payroll originals from non-admins', () => {
    const onOpen = vi.fn();
    render(<CashBody record={row} onOpenAdvanceRequest={onOpen} />);
    fireEvent.click(screen.getByRole('button', { name: '查看原申请与借款记录' }));
    expect(onOpen).toHaveBeenCalledWith('r1');
    expect(screen.getByText('付款 · 原对方 张三 · 原资金日期 2026-11-02')).toBeTruthy();
    expect(screen.getByText('借方')).toBeTruthy();
    expect(screen.getByText('薪资资金原件请由有权限的管理员核对。')).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('lists originals for an administrator', () => {
    render(<CashBody record={row} admin />);
    expect(screen.getByRole('link', { name: '回单.pdf' }).getAttribute('href')).toMatch(/\/cash-originals\/n1\/f1$/);
  });
});
