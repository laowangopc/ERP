import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleReceipts, receiptAudience } from './PeopleReceipts';

const employee = { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发', status: 'active' } };
const opening = { id: 'op1', version: 2, fields: { code: 'YTD-1', managed_from: '2026-01-01', employee_id: 'e1', tax_year: 2026 } };
const openingRecord = { id: 'op1', version: 2, kind: 'opening', mode: 'payroll', actions: [], employee, check: {}, successors: [], originals: [],
  data: { status: 'approved', approved: { version: 2 }, history: [], fields: { code: 'YTD-1', name: '2026 期初', employee_id: 'e1', tax_year: 2026, managed_from: '2026-01-01',
    opening: { income: '0', exempt: '0', withheld: '0' } } } };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"n1"}'); }
    if (url.includes('/receipts/profile')) return new Response(JSON.stringify({ operator: true, reviewer: false, employee: null, binding_version: null }));
    if (url.includes('/receipts/employees')) return new Response(JSON.stringify({ items: [employee] }));
    if (url.includes('/options/openings')) return new Response(JSON.stringify({ items: [opening] }));
    if (url.includes('/options/payments')) return new Response(JSON.stringify({ batch_version: 7, items: [{ id: 'pay1', version: 1, code: 'FK-1', posting_date: '2026-10-10', total: '50000' }],
      zero_accruals: [{ id: 'acc1', version: 3, code: 'RZ-1', posting_date: '2026-09-30' }] }));
    if (url.includes('/options/coverage')) return new Response(JSON.stringify({ items: [{ id: 'i1', code: 'FS-1', paid_on: '2026-02-10', sequence: 1, approved_version: 1, sha256: 'abc',
      amounts: { income: '9000', exempt: '0', withheld: '120' } }] }));
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.endsWith('/receipts/opening/op1')) return new Response(JSON.stringify(openingRecord));
    if (url.includes('/payroll/receipts/')) return new Response(JSON.stringify({ items: [] }));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按原件登记' } });
  fireEvent.click(within(form).getByLabelText('已对照个人实际发生、原单与核对依据，保留原记录和历史报告'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('PeopleReceipts', () => {
  it('keys the audience on role and employee link', () => {
    expect(receiptAudience({ operator: true, reviewer: false, employee: null })).not.toBe(receiptAudience({ operator: false, reviewer: false, employee: null }));
  });

  it('records a zero-net income from a payroll batch: net fixed at 0, the accrual instead of a payment', async () => {
    const posts = mockApi();
    render(<PeopleReceipts open={{ batchId: 'b1', employee }} />);
    const form = await screen.findByRole('form', { name: '填写个人实际发生与已预扣' });
    fireEvent.change(within(form).getByLabelText('记录名称'), { target: { value: '10 月工资' } });
    fireEvent.change(within(form).getByLabelText('本次个人到账净额（元）'), { target: { value: '8500' } });
    fireEvent.change(within(form).getByLabelText('本次发生方式'), { target: { value: 'zero_net' } });
    expect((within(form).getByLabelText('本次个人到账净额（元）') as HTMLInputElement).value).toBe('0.00');
    await within(form).findByRole('option', { name: 'RZ-1 · 账务日期 2026-09-30' });
    fireEvent.change(within(form).getByLabelText('原已入账工资费用'), { target: { value: 'acc1' } });
    fireEvent.change(within(form).getByLabelText('个人实际日期（按本次原件填写）'), { target: { value: '2026-10-10' } });
    for (const label of ['收入（元）', '免税收入（元）', '已预扣税额（元）', '本次员工扣款（元）']) fireEvent.change(within(form).getByLabelText(label), { target: { value: '0' } });
    fireEvent.change(within(form).getByLabelText('本次已预扣核对依据定位'), { target: { value: '扣缴明细第 1 页' } });
    fireEvent.change(within(form).getByLabelText('收入与完整扣款结清的原件定位'), { target: { value: '结算单第 2 页' } });
    fireEvent.click(within(form).getByRole('button', { name: '读取本员工本年度期初' }));
    await within(form).findByRole('option', { name: 'YTD-1 · 从 2026-01-01 接续' });
    fireEvent.change(within(form).getByLabelText('本单位核准年度期初'), { target: { value: 'op1' } });
    finish(form, '填写个人实际发生与已预扣');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/payroll/receipts/income');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { employee_id: 'e1', tax_year: 2026, batch_id: 'b1', batch_version: 7, settlement_mode: 'zero_net', payment_id: null,
      zero_accrual_id: 'acc1', zero_accrual_version: 3, net_paid: '0.00', bank_line_reference: null, opening_id: 'op1', paid_on: '2026-10-10' } });
  });

  it('checks a coverage range from an approved opening only after reading the full list', async () => {
    const posts = mockApi();
    render(<PeopleReceipts open={{ kind: 'opening', id: 'op1' }} />);
    fireEvent.click(await screen.findByRole('button', { name: '核对接续发生区间' }));
    const form = screen.getByRole('form', { name: '填写发生区间核对' });
    fireEvent.change(within(form).getByLabelText('记录名称'), { target: { value: '上半年核对' } });
    fireEvent.change(within(form).getByLabelText('区间结束日期'), { target: { value: '2026-06-30' } });
    fireEvent.change(within(form).getByLabelText('区间核对原件及定位'), { target: { value: '上半年工资台账' } });
    await within(form).findByRole('option', { name: 'YTD-1 · 从 2026-01-01 接续' });
    fireEvent.change(within(form).getByLabelText('本单位核准年度期初'), { target: { value: 'op1' } });
    finish(form, '填写发生区间核对');
    expect(await within(form).findByText('请按当前员工、年度和日期重新读取完整发生清单。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取完整个人发生清单' }));
    expect(await within(form).findByText('FS-1')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '确认填写发生区间核对' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { opening_id: 'op1', starts_on: '2026-01-01', ends_on: '2026-06-30', receipts: [{ id: 'i1', approved_version: 1, sha256: 'abc' }], zero_reason: null } });
  });
});
