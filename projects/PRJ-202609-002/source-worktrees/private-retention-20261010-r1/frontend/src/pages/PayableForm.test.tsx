import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PayableForm, billBalance, type PayableKind } from './PayableForm';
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
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const suppliers = [{ id: 'sp1', code: 'S-1', name: '供应商甲', status: 'active', supplier_profile: { payment_term_days: 30 } },
  { id: 'sp0', code: 'S-0', name: '旧供应商', status: 'inactive' }];
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }];
const common = { base: '/b', suppliers, accounts, defaultBank: '1002' };
const saved = { id: 'n1', version: 1, kind: 'erp_business_bill', data: {} };
const receipt = rec('rc1', 'receipt', { code: 'RC-1', posting_date: '2000-01-01', delivery_reference: 'DN-1', references: { supplier: { id: 'sp1' } } });
const bill = rec('b1', 'bill', { code: 'BILL-1', invoice_number: 'INV-1', totals: { total: '100.00' }, paid_total: '30.00', credit_total: '0.00' }, 5);
const renderForm = (kind: PayableKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<PayableForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};

describe('billBalance', () => {
  it('pays what is open and refunds what was overpaid', () => {
    expect(billBalance(bill, 'pay')).toBe('70.00');
    expect(billBalance(bill, 'refund')).toBe('0.00');
    const over = rec('b2', 'bill', { totals: { total: '100.00' }, paid_total: '120.50', credit_total: '0', settlement_total: '0' });
    expect(billBalance(over, 'refund')).toBe('20.50');
    expect(billBalance(over, 'pay')).toBe('0.00');
  });
});

describe('PayableForm', () => {
  it('registers a bill from a receipt with the supplier term as due date', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/receipt-basis/rc1')) return { receipt, billable_lines: [{ receipt_line_id: 'rl1', receipt_id: 'rc1', item_name: '纸张', available_quantity: '4' },
        { receipt_line_id: 'rl2', receipt_id: 'rc1', item_name: '墨盒', available_quantity: '1' }] };
      return { items: [receipt] };
    });
    const onSaved = renderForm('bill', { receipt });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(await within(form).findAllByText(/· RC-1$/)).toHaveLength(2);
    expect((within(form).getByLabelText('原收货供应商') as HTMLSelectElement).value).toBe('sp1');
    expect(within(form).getByRole('option', { name: 'S-0 · 旧供应商（历史资料）' })).toBeTruthy();
    expect(within(form).getByText('供应商档案账期 30 天，已据此填入到期日建议；如本张发票有单独约定，可直接修改。')).toBeTruthy();
    change(within(form).getByLabelText('开具日期'), '2026-12-01');
    const invoiceDate = (within(form).getByLabelText('开具日期') as HTMLInputElement).value;
    expect(invoiceDate).toBe('2026-12-01');
    const [paper, ink] = within(form).getAllByLabelText('本次开票数量') as HTMLInputElement[];
    expect(paper.value).toBe('4');
    change(ink, '0');
    within(form).getAllByLabelText('发票未税单价（元）').forEach((el) => change(el, '10'));
    change(within(form).getByLabelText('发票或结算单号'), 'INV-9');
    change(within(form).getByLabelText('办理说明'), '收到发票');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/bill');
    expect(post.body).toMatchObject({ fields: { supplier_id: 'sp1', invoice_number: 'INV-9', invoice_date: '2026-12-01',
      lines: [{ receipt_id: 'rc1', receipt_line_id: 'rl1', quantity: '4', unit_price: '10', tax_rate: '0' }] } });
    expect((post.body as { fields: { lines: object[] } }).fields.lines).toHaveLength(1);
    expect(calls.some((c) => c.url.includes('/receipt-basis/rc1?posting_date='))).toBe(true);
  });

  it('corrects a bill against the original and its version, also when editing the draft', async () => {
    const calls = mockApi((_u, body) => (body ? saved : { items: [] }));
    const original = rec('b1', 'bill', { invoice_number: 'INV-1', invoice_date: '2026-11-01', due_date: '2026-12-01', posting_date: '2026-11-02',
      references: { supplier: { id: 'sp1' } }, lines: [{ id: 'bl1', receipt_id: 'rc1', receipt_line_id: 'rl1', item_name: '纸张', quantity: '4', unit_price: '10', tax_rate: '13' }] }, 5);
    const onSaved = renderForm('bill_correction', { bill: original });
    let form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).queryByLabelText('查找更多来源单据')).toBeNull();
    expect((within(form).getByLabelText('到期日期') as HTMLInputElement).value).toBe('2026-12-01');
    change(within(form).getByLabelText('发票未税单价（元）'), '9');
    change(within(form).getByLabelText('办理说明'), '单价更正');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { bill_id: 'b1', bill_version: 5,
      lines: [{ receipt_id: 'rc1', receipt_line_id: 'rl1', quantity: '4', unit_price: '9', tax_rate: '13' }] } });
    cleanup();
    const calls2 = mockApi((_u, body) => (body ? saved : { items: [] }));
    const draft = rec('bc1', 'bill_correction', { target_id: 'b1', target_version: 5, invoice_number: 'INV-1', references: { supplier: { id: 'sp1' } }, lines: [] }, 2);
    const onSaved2 = renderForm('bill_correction', { row: draft });
    form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('办理说明'), '再改');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved2).toHaveBeenCalled());
    const post = calls2.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/bill_correction/bc1/actions/edit');
    expect(post.body).toMatchObject({ version: 2, fields: { bill_id: 'b1', bill_version: 5 } });
  });

  it('pays a seeded bill for its open balance', async () => {
    const calls = mockApi((_u, body) => (body ? saved : { items: [] }));
    const onSaved = renderForm('payment', { bill });
    const form = await screen.findByRole('form', { name: '表单' });
    expect((within(form).getByLabelText('本次结算金额（元）') as HTMLInputElement).value).toBe('70.00');
    expect(form.querySelector('[data-refund-source]')!.hasAttribute('hidden')).toBe(true);
    change(within(form).getByLabelText('办理说明'), '按期付款');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { direction: 'pay', bank_account: '1002', correction_of: null,
      allocations: [{ bill_id: 'b1', bill_version: 5, amount: '70.00' }] } });
  });

  it('refunds against an original payment found for the bill', async () => {
    const over = rec('b2', 'bill', { code: 'BILL-2', totals: { total: '100.00' }, paid_total: '130.00', credit_total: '0' }, 3);
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/supplier-refund-sources/b2')) {
        return url.includes('q=PAY-1') ? { items: [{ id: 'p1', code: 'PAY-1', posting_date: '2026-11-03', unrefunded: '30.00' }] } : { items: [] };
      }
      if (url.includes('/documents/bill')) return { items: [over] };
      return { items: [] };
    });
    const onSaved = renderForm('payment');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('应付发票'), 'b2');
    change(within(form).getByLabelText('办理类型'), 'refund');
    await waitFor(() => expect((within(form).getByLabelText('本次结算金额（元）') as HTMLInputElement).value).toBe('30.00'));
    expect(await within(form).findByText('没有可选原付款。请核对单号，或从原预付款办理退回。')).toBeTruthy();
    change(within(form).getByLabelText('按付款单号查找'), 'PAY-1');
    fireEvent.click(within(form).getByRole('button', { name: '查找原付款' }));
    expect(await within(form).findByText('请选择实际退款所对应的付款单。')).toBeTruthy();
    change(within(form).getByLabelText('本次退款对应的付款单'), 'p1');
    change(within(form).getByLabelText('办理说明'), '供应商退款');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { direction: 'refund', allocations: [{ bill_id: 'b2', bill_version: 3, amount: '30.00', refund_of: 'p1' }] } });
  });

  it('refuses a payment correction code that does not match one cancelled payment', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('status=cancelled')) return { items: [] };
      return { items: [] };
    });
    renderForm('payment', { bill });
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('更正的原付款单编号（可选）'), 'PAY-OLD');
    fireEvent.submit(form);
    expect(await within(form).findByText('未找到已冲销的原付款单，请核对编号。')).toBeTruthy();
    expect(calls.some((c) => c.body)).toBe(false);
  });

  it('returns goods from a receipt chosen in the form', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/receipt-basis/rc1')) return { receipt, return_options: [{ receipt_id: 'rc1', receipt_line_id: 'rl1', item_name: '纸张', bill_code: 'BILL-1', bill_id: 'b1', available_quantity: '3', quantity: '9' }] };
      return { items: [receipt] };
    });
    const onSaved = renderForm('return');
    const form = await screen.findByRole('form', { name: '表单' });
    fireEvent.click(within(form).getByRole('button', { name: '加入可退明细' }));
    expect(await within(form).findByText('请选择收货来源。')).toBeTruthy();
    change(within(form).getByLabelText('增加退货来源'), 'rc1');
    fireEvent.click(within(form).getByRole('button', { name: '加入可退明细' }));
    expect(await within(form).findByText('纸张 · BILL-1 · 可选数量 3')).toBeTruthy();
    expect((within(form).getByLabelText('本次退货数量') as HTMLInputElement).value).toBe('0');
    change(within(form).getByLabelText('本次退货数量'), '2');
    change(within(form).getByLabelText('退货凭据编号'), 'RT-1');
    change(within(form).getByLabelText('办理说明'), '质量问题');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { return_reference: 'RT-1', lines: [{ receipt_id: 'rc1', receipt_line_id: 'rl1', quantity: '2', bill_id: 'b1' }] } });
  });

  it('reports a receipt with nothing left to bill', async () => {
    mockApi((url) => (url.includes('/receipt-basis/') ? { receipt, billable_lines: [] } : { items: [receipt] }));
    renderForm('bill');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('增加收货来源'), 'rc1');
    fireEvent.click(within(form).getByRole('button', { name: '加入收货明细' }));
    expect(await within(form).findByText('此收货没有可开票数量。')).toBeTruthy();
    expect(within(form).getByText('当前供应商未登记账期天数，请按发票或合同约定填写到期日。')).toBeTruthy();
  });
});
