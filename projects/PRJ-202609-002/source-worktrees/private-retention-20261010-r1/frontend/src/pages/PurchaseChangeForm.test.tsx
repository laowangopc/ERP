import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PurchaseChangeForm } from './PurchaseChangeForm';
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
const items = [{ id: 'i1', data: { code: 'PAPER', name: '纸张' } }];
const warehouses = [{ id: 'w1', data: { code: 'MAIN', name: '主仓' } }];
const historical = {
  organization: [], project: [], cost_center: [{ id: 'cc1', code: 'CC', name: '行政', status: 'active' }],
  supplier: [{ id: 's1', code: 'SUP', name: '供应商甲', status: 'active' }, { id: 's2', code: 'OLD', name: '旧供应商', status: 'inactive' }],
};
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const order = (extra: Record<string, unknown> = {}) => rec('o1', 'order', {
  code: 'PO-1', title: '办公纸张', status: 'approved', expected_date: '2026-11-01', note: '原说明', requisition_id: 'rq1', totals: { total: '1130.00' },
  references: { supplier: { id: 's1' }, cost_center: { id: 'cc1' } },
  lines: [
    { id: 'L1', item_id: 'i9', item_code: 'INK', item_name: '墨盒', warehouse_id: 'w1', quantity: '10', unit: '盒', unit_price: '100', net: '1000.00', tax_rate: '13' },
    { id: 'L2', item_id: 'i1', warehouse_id: 'w1', quantity: '5', unit: '包', unit_price: '20', net: '100.00', tax_rate: '13' },
  ], ...extra,
}, 4);
const quote = rec('q2', 'quotation', {
  code: 'QT-2', status: 'approved', requisition_id: 'rq1', reference: '新报价', quoted_date: '2026-10-01', valid_until: '2026-12-31',
  references: { supplier: { name: '供应商甲' } }, lines: [{ id: 'QL1', item_id: 'i1', item_name: '纸张', quantity: '3', unit: '包', unit_price: '18', tax_rate: '13' }],
}, 2);
const constraints = { has_activity: true, lines: { L1: { protected: true, minimum: '4' } } };
const saved = { id: 'n1', version: 1, kind: 'erp_business_order_change', data: {} };

describe('PurchaseChangeForm', () => {
  it('reads the seeded order, keeps protected lines and saves the change', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/record/o1')) return { record: order(), change_constraints: constraints };
      if (url.includes('/documents/order')) return { items: [] };
      return { items: [] };
    });
    const onSaved = vi.fn();
    render(<PurchaseChangeForm base="/b" orderId="o1" items={items} warehouses={warehouses} historicalMasters={historical} onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建采购订单变更' });
    expect(await within(form).findByText('PO-1 · 原订单含税合计 1,130.00 元。已有收货或资金记录，原供应商和归属保持原样。')).toBeTruthy();
    expect((within(form).getByLabelText('申请变更的原订单') as HTMLSelectElement).value).toBe('o1');
    expect((within(form).getByLabelText('变更后采购名称') as HTMLInputElement).value).toBe('办公纸张');
    // Orders with receipts or payments keep their supplier and references.
    expect((within(form).getByLabelText('供应商') as HTMLSelectElement).disabled).toBe(true);
    expect((within(form).getByLabelText('供应商') as HTMLSelectElement).value).toBe('s1');
    const first = within(form).getByRole('group', { name: '变更明细 1' });
    expect(within(first).getByText('原数量 10 盒 · 原未税单价 100 元 · 原未税金额 1,000.00 元')).toBeTruthy();
    expect(within(first).getByText(/总数量至少保留 4/)).toBeTruthy();
    expect((within(first).getByLabelText('采购品目') as HTMLSelectElement).disabled).toBe(true);
    // The original item that is no longer in the catalog is still offered.
    expect(within(first).getByRole('option', { name: 'INK · 墨盒（原订单）' })).toBeTruthy();
    expect(within(first).queryByRole('button', { name: '移除此未履约明细' })).toBeNull();
    change(within(first).getByLabelText('变更后总数量'), '6');
    fireEvent.click(within(within(form).getByRole('group', { name: '变更明细 2' })).getByRole('button', { name: '移除此未履约明细' }));
    change(within(form).getByLabelText('本次变更原因'), '减少数量');
    fireEvent.click(within(form).getByRole('button', { name: '保存订单变更草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/order_change');
    expect(post.body).toMatchObject({ version: 0, reason: '减少数量', fields: {
      order_id: 'o1', source_version: 4, title: '办公纸张', expected_date: '2026-11-01', note: '原说明', quotation_id: null, quotation_version: null,
      references: { organization: null, supplier: 's1', project: null, cost_center: 'cc1' },
      lines: [{ id: 'L1', item_id: 'i9', warehouse_id: 'w1', quantity: '6', unit_price: '100', tax_rate: '13' }],
    } });
  });

  it('reads a new quotation and adds its lines', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/record/o1')) return { record: order(), change_constraints: { has_activity: false, lines: {} } };
      if (url.includes('/record/q2')) return { record: quote };
      if (url.includes('/documents/order')) return { items: [order()] };
      if (url.includes('/documents/quotation')) return { items: [quote, rec('q3', 'quotation', { code: 'QT-3', requisition_id: 'other', references: {} })] };
      return undefined;
    });
    const onSaved = vi.fn();
    render(<PurchaseChangeForm base="/b" items={items} warehouses={warehouses} historicalMasters={historical} onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建采购订单变更' });
    fireEvent.click(within(form).getByRole('button', { name: '读取新报价' }));
    expect(await within(form).findByText('请先读取当前订单。')).toBeTruthy();
    change(within(form).getByLabelText('申请变更的原订单'), 'o1');
    fireEvent.click(within(form).getByRole('button', { name: '读取当前订单并核对' }));
    expect(await within(form).findByText(/本次可核对供应商和归属/)).toBeTruthy();
    // Without receipts the supplier can change; requisition orders keep the other references.
    expect((within(form).getByLabelText('供应商') as HTMLSelectElement).disabled).toBe(false);
    expect((within(form).getByLabelText('成本中心') as HTMLSelectElement).disabled).toBe(true);
    const quoteSelect = within(form).getByLabelText('本次变更新报价（按需要选择）') as HTMLSelectElement;
    expect([...quoteSelect.options].map((o) => o.value)).toEqual(['', 'q2']);
    change(quoteSelect, 'q2');
    fireEvent.click(within(form).getByRole('button', { name: '加入新报价明细' }));
    expect(await within(form).findByText('请先读取当前选择的新报价。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取新报价' }));
    expect(await within(form).findByText(/供应商甲 · 有效期 2026-10-01 至 2026-12-31/)).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '加入新报价明细' }));
    const added = await within(form).findByRole('group', { name: '变更明细 3' });
    expect(within(added).getByText('新增明细，审批通过后才增加采购承诺。')).toBeTruthy();
    expect((within(added).getByLabelText('对应新报价明细') as HTMLSelectElement).value).toBe('QL1');
    change(within(added).getByLabelText('收货仓库'), 'w1');
    change(within(form).getByLabelText('本次变更原因'), '改用新报价');
    fireEvent.click(within(form).getByRole('button', { name: '保存订单变更草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const fields = (calls.find((c) => c.body)!.body as { fields: { quotation_id: string; quotation_version: number; lines: Record<string, string>[] } }).fields;
    expect(fields.quotation_id).toBe('q2');
    expect(fields.quotation_version).toBe(2);
    expect(fields.lines).toHaveLength(3);
    expect(fields.lines[2]).toMatchObject({ item_id: 'i1', warehouse_id: 'w1', quantity: '3', unit_price: '18', tax_rate: '13', quotation_line_id: 'QL1' });
    // Original lines carry no new-quotation line unless one is chosen.
    expect(fields.lines[0]).not.toHaveProperty('quotation_line_id');
  });

  it('refuses an order that is not approved and finds more records', async () => {
    mockApi((url) => {
      if (url.includes('/record/o1')) return { record: order({ status: 'closed' }), change_constraints: constraints };
      if (url.includes('q=PO')) return { items: [order()], next: 'more' };
      return { items: [] };
    });
    render(<PurchaseChangeForm base="/b" items={items} warehouses={warehouses} historicalMasters={historical} onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建采购订单变更' });
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入可选记录' }));
    expect(await within(form).findByText('请填写完整编号或名称。')).toBeTruthy();
    change(within(form).getByLabelText('按订单或报价编号查找'), 'PO');
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入可选记录' }));
    expect(await within(form).findByText('找到 1 项。还有更多，请用完整编号缩小范围。')).toBeTruthy();
    change(within(form).getByLabelText('申请变更的原订单'), 'o1');
    fireEvent.click(within(form).getByRole('button', { name: '读取当前订单并核对' }));
    expect(await within(form).findByText('请选择已审批且仍在执行的采购订单。')).toBeTruthy();
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取当前所选订单并核对变更。')).toBeTruthy();
  });

  it('edits a draft with its new quotation and shows a server refusal', async () => {
    const draft = rec('d1', 'order_change', {
      order_id: 'o1', new_quotation_id: 'q2', title: '变更后名称', expected_date: '2026-11-15', note: '', references: { supplier: { id: 's1' } },
      lines: [{ id: 'L2', item_id: 'i1', warehouse_id: 'w1', quantity: '3', unit_price: '18', tax_rate: '13', change_quotation_line_id: 'QL1' }],
    }, 9);
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '变更数量超过原需求剩余量。' }), { status: 409 });
      if (url.includes('/record/o1')) return { record: order(), change_constraints: { has_activity: false, lines: {} } };
      if (url.includes('/record/q2')) return { record: quote };
      return { items: [] };
    });
    const onSaved = vi.fn();
    render(<PurchaseChangeForm base="/b" row={draft} items={items} warehouses={warehouses} historicalMasters={historical} onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '修改采购订单变更' });
    const line = await within(form).findByRole('group', { name: '变更明细 1' });
    expect((within(form).getByLabelText('变更后采购名称') as HTMLInputElement).value).toBe('变更后名称');
    expect((within(form).getByLabelText('本次变更新报价（按需要选择）') as HTMLSelectElement).value).toBe('q2');
    expect((within(line).getByLabelText('对应新报价明细') as HTMLSelectElement).value).toBe('QL1');
    change(within(form).getByLabelText('本次变更原因'), '修改草稿');
    fireEvent.click(within(form).getByRole('button', { name: '保存订单变更草稿' }));
    expect(await within(form).findByText('变更数量超过原需求剩余量。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/order_change/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 9, fields: { quotation_id: 'q2', quotation_version: 2, lines: [{ id: 'L2', quotation_line_id: 'QL1' }] } });
  });
});
