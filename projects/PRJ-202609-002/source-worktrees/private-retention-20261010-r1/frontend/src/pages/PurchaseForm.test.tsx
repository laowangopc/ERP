import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PurchaseForm, dec, type PurchaseKind } from './PurchaseForm';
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
const named = (id: string, code: string, name: string) => ({ id, data: { code, name } });
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部' }], supplier: [{ id: 'sp1', code: 'S-1', name: '供应商甲' }], project: [], cost_center: [] };
const common = { base: '/b', items: [named('it1', 'I-1', '纸张')], warehouses: [named('wh1', 'W-1', '主仓')], masters };
const saved = { id: 'n1', version: 1, kind: 'erp_business_order', data: {} };
const renderForm = (kind: PurchaseKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<PurchaseForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};
const fillLine = (scope: HTMLElement) => {
  change(within(scope).getByLabelText('品目'), 'it1');
  change(within(scope).getByLabelText('收货仓库'), 'wh1');
};

describe('dec', () => {
  it('reads up to six decimal places', () => {
    expect(dec('1.5')).toBe(1500000n);
    expect(dec('-0.000001')).toBe(-1n);
    expect(dec('1.1234567')).toBeNull();
  });
});

describe('PurchaseForm', () => {
  it('creates an order that requires a supplier', async () => {
    const calls = mockApi((_u, body) => (body ? saved : undefined));
    const onSaved = renderForm('order');
    const form = await screen.findByRole('form', { name: '表单' });
    expect((within(form).getByLabelText('供应商') as HTMLSelectElement).required).toBe(true);
    expect((within(form).getByLabelText('项目') as HTMLSelectElement).required).toBe(false);
    change(within(form).getByLabelText('采购名称'), '纸张采购');
    change(within(form).getByLabelText('供应商'), 'sp1');
    fillLine(form);
    change(within(form).getByLabelText('未税单价（元）'), '12.5');
    fireEvent.click(within(form).getByRole('button', { name: '增加明细' }));
    const second = within(form).getByRole('group', { name: '业务明细 2' });
    fireEvent.click(within(second).getByRole('button', { name: '移除此明细' }));
    change(within(form).getByLabelText('办理说明'), '季度采购');
    fireEvent.click(within(form).getByRole('button', { name: '保存记录' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/order');
    expect(post.body).toMatchObject({ version: 0, reason: '季度采购', fields: { title: '纸张采购', note: '',
      references: { organization: null, supplier: 'sp1', project: null, cost_center: null },
      lines: [{ item_id: 'it1', warehouse_id: 'wh1', quantity: '1', unit_price: '12.5', tax_rate: '0' }] } });
  });

  it('edits a requisition with an optional supplier and zero budget price', async () => {
    const calls = mockApi((_u, body) => (body ? saved : undefined));
    const row = rec('rq1', 'requisition', { title: '旧需求', requested_date: '2026-12-01', needed_date: '2026-12-20', note: '原说明',
      references: { organization: { id: 'org1' } }, lines: [{ id: 'l1', item_id: 'it1', warehouse_id: 'wh1', quantity: '2' }] }, 3);
    const onSaved = renderForm('requisition', { row });
    const form = await screen.findByRole('form', { name: '表单' });
    expect((within(form).getByLabelText('供应商') as HTMLSelectElement).required).toBe(false);
    expect((within(form).getByLabelText('组织') as HTMLSelectElement).value).toBe('org1');
    expect((within(form).getByLabelText('预算未税单价（元，可填零）') as HTMLInputElement).value).toBe('0');
    change(within(form).getByLabelText('办理说明'), '改日期');
    fireEvent.click(within(form).getByRole('button', { name: '保存修改' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/requisition/rq1/actions/edit');
    expect(post.body).toMatchObject({ version: 3, fields: { title: '旧需求', needed_date: '2026-12-20', note: '原说明',
      references: { organization: 'org1' }, lines: [{ id: 'l1', quantity: '2', unit_price: '0' }] } });
  });

  it('quotes against a requisition chosen in the form', async () => {
    const requisition = rec('rq1', 'requisition', { code: 'RQ-1', title: '纸张需求', lines: [{ id: 'rl1', item_name: '纸张', quantity: '5', unit_price: '9' }] });
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/record/rq1')) return { record: requisition };
      if (url.includes('/documents/requisition?') && url.includes('q=RQ')) return { items: [requisition] };
      return { items: [] };
    });
    const onSaved = renderForm('quotation');
    const form = await screen.findByRole('form', { name: '表单' });
    fireEvent.click(within(form).getByRole('button', { name: '加入需求明细' }));
    expect(await within(form).findByText('请选择采购需求。')).toBeTruthy();
    change(within(form).getByLabelText('查找更多来源单据'), 'RQ');
    fireEvent.click(within(form).getByRole('button', { name: '按编号或名称查找来源' }));
    expect(await within(form).findByText('找到 1 份来源；可在来源选择框中选择。')).toBeTruthy();
    expect(calls.some((c) => c.url.includes('status=approved'))).toBe(true);
    change(within(form).getByLabelText('采购需求'), 'rq1');
    fireEvent.click(within(form).getByRole('button', { name: '加入需求明细' }));
    expect(await within(form).findByText('纸张')).toBeTruthy();
    expect((within(form).getByLabelText('报价未税单价（元）') as HTMLInputElement).value).toBe('');
    expect((within(form).getByLabelText('报价数量') as HTMLInputElement).value).toBe('5');
    change(within(form).getByLabelText('报价未税单价（元）'), '8');
    change(within(form).getByLabelText('报价供应商'), 'sp1');
    change(within(form).getByLabelText('供应商报价凭据编号'), 'QT-9');
    change(within(form).getByLabelText('办理说明'), '供应商报价');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { requisition_id: 'rq1', supplier_id: 'sp1', reference: 'QT-9',
      lines: [{ requisition_line_id: 'rl1', quantity: '5', unit_price: '8', tax_rate: '0' }] } });
  });

  it('starts a quotation from a seeded requisition without a picker', async () => {
    mockApi(() => ({ items: [] }));
    const requisition = rec('rq2', 'requisition', { code: 'RQ-2', lines: [{ id: 'rl2', item_name: '墨盒', quantity: '1' }] });
    renderForm('quotation', { requisition });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).getByText('来源需求：RQ-2')).toBeTruthy();
    expect(within(form).queryByLabelText('采购需求')).toBeNull();
    expect(within(form).queryByLabelText('查找更多来源单据')).toBeNull();
    expect(within(form).getByText('墨盒')).toBeTruthy();
  });

  it('awards a quotation into an order', async () => {
    const calls = mockApi((_u, body) => (body ? saved : undefined));
    const quotation = rec('q1', 'quotation', { code: 'QT-1', references: { supplier: { name: '供应商甲' } }, lines: [{ id: 'ql1', item_name: '纸张', unit_price: '8', quantity: '5' }] }, 2);
    const onSaved = renderForm('award', { row: quotation });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).getByText('来源报价：QT-1 · 已选供应商 供应商甲')).toBeTruthy();
    expect(within(form).getByText('纸张 · 报价单价 8 元')).toBeTruthy();
    change(within(form).getByLabelText('本次下单数量'), '3');
    change(within(form).getByLabelText('办理说明'), '中标');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/quotation/q1/actions/award');
    expect(post.body).toMatchObject({ version: 2, fields: { lines: [{ id: 'ql1', quantity: '3' }] } });
  });

  it('receives the remaining quantities of an order and drops zero lines', async () => {
    const order = rec('o1', 'order', { code: 'PO-1', title: '纸张', order_date: '2000-01-01', lines: [
      { id: 'ol1', item_name: '纸张', quantity: '10', unit: '箱' }, { id: 'ol2', item_name: '墨盒', quantity: '2', unit: '个' }, { id: 'ol3', item_name: '笔', quantity: '1', unit: '支' }] }, 4);
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/record/o1')) return { record: order, received: { ol1: '4', ol3: '1' } };
      return undefined;
    });
    const onSaved = renderForm('receipt', { order });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).getByText('来源订单：PO-1 · 纸张')).toBeTruthy();
    expect(within(form).queryByText(/笔/)).toBeNull();
    const [paper, ink] = within(form).getAllByLabelText('本次实收数量') as HTMLInputElement[];
    expect(paper.value).toBe('6.000000');
    expect(ink.value).toBe('2.000000');
    change(ink, '0');
    change(within(form).getByLabelText('送货单或验收凭据编号'), 'DN-1');
    change(within(form).getByLabelText('办理说明'), '到货');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { order_id: 'o1', delivery_reference: 'DN-1',
      lines: [{ order_line_id: 'ol1', quantity: '6.000000' }] } });
    expect((calls.find((c) => c.body)!.body as { fields: { lines: object[] } }).fields.lines).toHaveLength(1);
  });

  it('shows a server refusal inline', async () => {
    mockApi((_u, body) => (body ? new Response(JSON.stringify({ detail: '供应商已停用' }), { status: 409 }) : undefined));
    renderForm('order');
    const form = await screen.findByRole('form', { name: '表单' });
    fireEvent.submit(form);
    expect(await within(form).findByText('供应商已停用')).toBeTruthy();
  });
});
