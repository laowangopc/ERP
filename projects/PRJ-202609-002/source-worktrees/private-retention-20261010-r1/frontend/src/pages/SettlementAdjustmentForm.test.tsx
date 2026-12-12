import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SettlementAdjustmentForm } from './SettlementAdjustmentForm';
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
  { data: { code: '6051', name: '结算差额收入', purpose: 'settlement_gain' } },
  { data: { code: '6711', name: '结算差额费用', purpose: 'settlement_loss' } },
];
const book = { settlement_gain: '6051', settlement_loss: '6711' };
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const bill = rec('b1', 'bill', { code: 'BILL-1', invoice_number: 'INV-1', references: { supplier: { name: '供应商甲' } } }, 3);
const basis = { record: bill, lines: [
  { id: 'L1', description: '纸张', balance: '1130.00', available_due: '1000.00', available_refund: '0.00' },
  { id: 'L2', description: '墨盒', balance: '226.00', available_due: '226.00', available_refund: '50.00' },
] };
const saved = { id: 'n1', version: 1, kind: 'erp_business_settlement_adjustment', data: {} };

describe('SettlementAdjustmentForm', () => {
  it('reads the seeded bill, shows the account and saves the non-zero lines', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/settlement-basis/bill/b1')) return basis;
      if (url.includes('/documents/bill')) return { items: [] };
      return undefined;
    });
    const onSaved = vi.fn();
    render(<SettlementAdjustmentForm base="/b" target={{ id: 'b1', kind: 'erp_business_bill', code: 'BILL-1' }} accounts={accounts} bookAccounts={book} onSaved={onSaved} />);
    const form = screen.getByRole('form', { name: '新建非现金结算差额' });
    expect(await within(form).findByText('BILL-1 · 供应商甲 · 以下可用金额已扣除其他待审批或待登记占用。')).toBeTruthy();
    // Reducing what we owe a supplier is a gain.
    expect(within(form).getByText('本次差额计入 6051 · 结算差额收入。')).toBeTruthy();
    expect(within(form).getByText('对方有依据地减免本方应付款。本次不登记银行资金；实际收付款请走原收付款入口。')).toBeTruthy();
    expect(within(form).getByRole('group', { name: '纸张' }).textContent).toContain('本方向当前可核销 1,000.00 元');
    change(within(within(form).getByRole('group', { name: '纸张' })).getByLabelText('本次非现金差额（元；不处理可留空）'), '0.3');
    expect(within(form).getByText('本次非现金差额合计 0.30 元。')).toBeTruthy();
    change(within(form).getByLabelText('结算协议或差额核对编号'), 'AGR-1');
    fireEvent.click(within(form).getByLabelText('我已核对结算依据，确认本次为非现金差额'));
    change(within(form).getByLabelText('办理说明'), '抹零');
    fireEvent.click(within(form).getByRole('button', { name: '保存差额草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/settlement_adjustment');
    expect(post.body).toMatchObject({ version: 0, reason: '抹零', fields: {
      target_kind: 'bill', target_id: 'b1', source_version: 3, direction: 'reduce_due', reason_kind: 'agreement', reference: 'AGR-1', confirmed_non_cash: true,
      lines: [{ source_line_id: 'L1', amount: '0.30' }],
    } });
    expect((post.body as { fields: { lines: unknown[] } }).fields.lines).toHaveLength(1);
  });

  it('switching direction updates the room and asks to confirm again', async () => {
    mockApi((url) => (url.includes('/settlement-basis/bill/b1') ? basis : { items: [bill] }));
    render(<SettlementAdjustmentForm base="/b" accounts={[accounts[0]]} bookAccounts={book} onSaved={vi.fn()} />);
    const form = screen.getByRole('form', { name: '新建非现金结算差额' });
    expect(await within(form).findByText('找到 1 份原单。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取原单与可用余额' }));
    expect(await within(form).findByText('请先选择原结算单。')).toBeTruthy();
    change(within(form).getByLabelText('原结算单'), 'b1');
    fireEvent.click(within(form).getByRole('button', { name: '读取原单与可用余额' }));
    await within(form).findByRole('group', { name: '墨盒' });
    fireEvent.click(within(form).getByLabelText('我已核对结算依据，确认本次为非现金差额'));
    change(within(form).getByLabelText('差额方向'), 'waive_refund');
    expect((within(form).getByLabelText('我已核对结算依据，确认本次为非现金差额') as HTMLInputElement).checked).toBe(false);
    expect(within(form).getByRole('group', { name: '墨盒' }).textContent).toContain('本方向当前可核销 50.00 元');
    // Waiving a refund owed by a supplier is a loss; no loss account is set up here.
    expect(within(form).getByText('请先由管理员按公司口径设置结算差额费用科目，再办理本次差额。')).toBeTruthy();
    change(within(within(form).getByRole('group', { name: '墨盒' })).getByLabelText('本次非现金差额（元；不处理可留空）'), '1.234');
    expect(within(form).getByText('金额最多填写两位小数。')).toBeTruthy();
  });

  it('changing the type clears the source and searches again', async () => {
    const calls = mockApi((url) => {
      if (url.includes('/documents/sale_delivery')) return { items: [rec('s1', 'sale_delivery', { code: 'SD-1', delivery_reference: '交付单' })], next: 'x' };
      return { items: [bill] };
    });
    render(<SettlementAdjustmentForm base="/b" accounts={accounts} bookAccounts={book} onSaved={vi.fn()} />);
    const form = screen.getByRole('form', { name: '新建非现金结算差额' });
    await within(form).findByRole('option', { name: 'BILL-1 · INV-1' });
    change(within(form).getByLabelText('原结算单类型'), 'sale_delivery');
    expect(await within(form).findByText('找到 1 份原单。还有更多，请输入完整编号缩小范围。')).toBeTruthy();
    expect([...(within(form).getByLabelText('原结算单') as HTMLSelectElement).options].map((o) => o.textContent)).toEqual(['请选择', 'SD-1 · 交付单']);
    expect(calls.some((c) => c.url.includes('/documents/sale_delivery?status=posted'))).toBe(true);
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取当前原单并核对可用余额。')).toBeTruthy();
  });

  it('edits a draft, keeping its line ids, and shows a server refusal', async () => {
    const draft = rec('d1', 'settlement_adjustment', { target_kind: 'bill', target_id: 'b1', target_code: 'BILL-1', direction: 'reduce_due', reason_kind: 'rounding', reference: 'R-1',
      posting_date: '2026-11-30', lines: [{ id: 'x1', source_line_id: 'L2', amount: '6.00' }] }, 8);
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '差额超过本方向可核销金额。' }), { status: 409 });
      if (url.includes('/settlement-basis/bill/b1')) return basis;
      return { items: [] };
    });
    const onSaved = vi.fn();
    render(<SettlementAdjustmentForm base="/b" row={draft} accounts={accounts} bookAccounts={book} onSaved={onSaved} />);
    const form = screen.getByRole('form', { name: '修改非现金结算差额' });
    const line = await within(form).findByRole('group', { name: '墨盒' });
    expect((within(line).getByLabelText('本次非现金差额（元；不处理可留空）') as HTMLInputElement).value).toBe('6.00');
    expect((within(form).getByLabelText('原结算单') as HTMLSelectElement).value).toBe('b1');
    fireEvent.click(within(form).getByLabelText('我已核对结算依据，确认本次为非现金差额'));
    change(within(form).getByLabelText('办理说明'), '修改差额');
    fireEvent.click(within(form).getByRole('button', { name: '保存差额草稿' }));
    expect(await within(form).findByText('差额超过本方向可核销金额。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/settlement_adjustment/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 8, fields: { reason_kind: 'rounding', lines: [{ id: 'x1', source_line_id: 'L2', amount: '6.00' }] } });
  });
});
