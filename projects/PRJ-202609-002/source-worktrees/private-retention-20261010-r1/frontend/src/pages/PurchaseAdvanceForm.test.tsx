import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PurchaseAdvanceForm } from './PurchaseAdvanceForm';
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
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }, { data: { code: '1003', name: '备用户', purpose: 'bank' } }];
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const order = rec('o1', 'order', { code: 'PO-1', title: '纸张', status: 'approved', references: { supplier: { name: '供应商甲' } }, totals: { total: '1130.00' } }, 4);
const advance = rec('pa1', 'purchase_advance', { code: 'PA-1', title: '预付', direction: 'pay', bank_account: '1003' }, 2);
const basis = (bills = [{ id: 'b1', version: 3, code: 'BILL-1', invoice_number: 'INV-1', available: '500.00' }]) => ({
  record: advance, order: { id: 'o1', version: 4, code: 'PO-1' }, bills,
  applications: [{ id: 'ap1', code: 'APP-1', bill_code: 'BILL-1', refundable: '200.00' }],
  position: { unused: '300.00' }, available_position: { unused: '250.00' },
});
const lists = (url: string) => {
  if (url.includes('/documents/order')) return { items: [order] };
  if (url.includes('/documents/purchase_advance?status=posted')) return { items: [advance, rec('pa9', 'purchase_advance', { code: 'PA-9', title: '退款', direction: 'refund' })] };
  return undefined;
};
const saved = { id: 'n1', version: 1, kind: 'erp_business_purchase_advance', data: {} };

describe('PurchaseAdvanceForm', () => {
  it('requests an advance against an approved order', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/record/o1')) return { record: order, purchase_cash_position: { used_and_reserved: '100.00', available: '1030.00' } };
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<PurchaseAdvanceForm base="/b" kind="purchase_advance" orderId="o1" direction="pay" accounts={accounts} defaultBank="1002" kindLabel="采购预付与退回" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建采购预付与退回' });
    expect(await within(form).findByText('PO-1 · 供应商甲 · 核准订单合计 1,130.00 元 · 已登记及待办理 100.00 元 · 当前可申请预付 1,030.00 元。')).toBeTruthy();
    expect(within(form).getByLabelText('原已登记采购预付款').closest('label')!.hidden).toBe(true);
    expect(within(form).queryByRole('button', { name: '增加已核销款退回分配' })).toBeNull();
    expect((within(form).getByLabelText('实际资金银行科目') as HTMLSelectElement).value).toBe('1002');
    change(within(form).getByLabelText('本次预付或退回总额（元）'), '500');
    change(within(form).getByLabelText('办理原因'), '按合同预付');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/purchase_advance');
    expect(post.body).toMatchObject({ version: 0, reason: '按合同预付', fields: {
      order_id: 'o1', source_version: 4, direction: 'pay', bank_account: '1002', amount: '500', advance_id: null, correction_of: null, applications: [],
    } });
  });

  it('refunds an advance, splitting off cleared amounts, and resolves a correction code', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/purchase-advances/pa1/basis')) return basis();
      if (url.includes('status=cancelled')) return { items: [rec('x1', 'purchase_advance', { code: 'PA-0', bank_reference: 'BANK-0' }), rec('x2', 'purchase_advance', { code: 'PA-0' })] };
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<PurchaseAdvanceForm base="/b" kind="purchase_advance" accounts={accounts} defaultBank="1002" kindLabel="采购预付与退回" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建采购预付与退回' });
    change(within(form).getByLabelText('办理类型'), 'refund');
    expect(within(form).getByLabelText('原采购订单').closest('label')!.hidden).toBe(true);
    // Only registered payments are refundable.
    expect([...(within(form).getByLabelText('原已登记采购预付款') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'pa1']);
    fireEvent.click(within(form).getByRole('button', { name: '增加已核销款退回分配' }));
    expect(await within(form).findByText('请先读取原预付款，再选择已核销款。')).toBeTruthy();
    change(within(form).getByLabelText('原已登记采购预付款'), 'pa1');
    fireEvent.click(within(form).getByRole('button', { name: '读取原单与当前余额' }));
    expect(await within(form).findByText('PA-1 · 原订单 PO-1 · 账面未用 300.00 元 · 扣除其他待办后可用 250.00 元。')).toBeTruthy();
    // A new refund takes the advance's bank account.
    expect((within(form).getByLabelText('实际资金银行科目') as HTMLSelectElement).value).toBe('1003');
    change(within(form).getByLabelText('本次预付或退回总额（元）'), '350');
    fireEvent.click(within(form).getByRole('button', { name: '增加已核销款退回分配' }));
    const part = await within(form).findByRole('group', { name: '原已核销款退回 1' });
    change(within(part).getByLabelText('原预付款核销单'), 'ap1');
    change(within(part).getByLabelText('本次退回核销款（元）'), '200');
    expect(within(form).getByText('原核销款退回 200.00 元 · 原未用预付款退回 150.00 元。')).toBeTruthy();
    change(within(form).getByLabelText('更正的原采购资金单编号（可选）'), 'PA-0');
    change(within(form).getByLabelText('办理原因'), '退回多付');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: {
      order_id: 'o1', source_version: 4, direction: 'refund', bank_account: '1003', amount: '350', advance_id: 'pa1', correction_of: 'x1',
      applications: [{ application_id: 'ap1', amount: '200' }],
    } });
  });

  it('clears an advance against a bill found beyond the first page', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/purchase-advances/pa1/basis?')) return basis([{ id: 'b7', version: 5, code: 'BILL-7', invoice_number: 'INV-7', available: '90.00' }]);
      if (url.includes('/purchase-advances/pa1/basis')) return { ...basis(), more_bills: true };
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<PurchaseAdvanceForm base="/b" kind="purchase_advance_apply" advanceId="pa1" billId="b7" billCode="BILL-7" accounts={accounts} kindLabel="采购预付核销" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建采购预付核销' });
    expect(await within(form).findByText(/还有更多发票，可按编号查找。/)).toBeTruthy();
    expect(within(form).queryByLabelText('办理类型')).toBeNull();
    expect(within(form).queryByLabelText('实际资金银行科目')).toBeNull();
    const bill = within(form).getByLabelText('本次核销的原发票') as HTMLSelectElement;
    expect([...bill.options].map((o) => o.value)).toEqual(['', 'b1', 'b7']);
    expect(bill.value).toBe('b7');
    change(within(form).getByLabelText('本次核销金额（元）'), '90');
    change(within(form).getByLabelText('办理原因'), '发票到达核销');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/purchase_advance_apply');
    expect(post.body).toMatchObject({ fields: { advance_id: 'pa1', advance_version: 2, bill_id: 'b7', bill_version: 5, amount: '90' } });
  });

  it('checks the source and shows a server refusal on edit', async () => {
    const draft = rec('d1', 'purchase_advance', { direction: 'pay', order_id: 'o1', total: '800.00', bank_account: '1003', posting_date: '2026-11-01' }, 6);
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '超过订单可申请预付余额。' }), { status: 409 });
      if (url.includes('/record/o1')) return { record: order, purchase_cash_position: { used_and_reserved: '0.00', available: '1130.00' } };
      if (url.includes('q=PO')) return { items: [order], next: 'x' };
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<PurchaseAdvanceForm base="/b" kind="purchase_advance" row={draft} accounts={accounts} defaultBank="1002" kindLabel="采购预付与退回" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '修改采购预付与退回' });
    await within(form).findByText(/当前可申请预付 1,130.00 元/);
    expect((within(form).getByLabelText('本次预付或退回总额（元）') as HTMLInputElement).value).toBe('800.00');
    expect((within(form).getByLabelText('实际资金银行科目') as HTMLSelectElement).value).toBe('1003');
    change(within(form).getByLabelText('按编号查找原单或发票'), 'PO');
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入可选记录' }));
    expect(await within(form).findByText('找到 1 项。还有更多，请用完整编号缩小范围。')).toBeTruthy();
    change(within(form).getByLabelText('办理原因'), '调整金额');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    expect(await within(form).findByText('超过订单可申请预付余额。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    expect(calls.find((c) => c.body)!.url).toBe('/b/record/purchase_advance/d1/actions/edit');
    // Switching to refund drops the read order: it must be read again.
    change(within(form).getByLabelText('办理类型'), 'refund');
    expect(within(form).getByText('请选择来源后读取并核对原单。')).toBeTruthy();
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取当前选择的来源并核对余额。')).toBeTruthy();
  });
});
