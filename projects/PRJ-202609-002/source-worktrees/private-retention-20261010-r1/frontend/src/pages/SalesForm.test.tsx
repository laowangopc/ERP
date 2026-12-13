import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SalesForm, type SalesKind } from './SalesForm';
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
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部' }], supplier: [], project: [], cost_center: [] };
const common = {
  base: '/b', customers: [named('cu1', 'C-1', '客户甲')], items: [named('it1', 'I-1', '纸张')], warehouses: [named('wh1', 'W-1', '主仓'), named('wh2', 'W-2', '退货仓')],
  masters, accounts: [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }], defaultBank: '1002',
};
const saved = { id: 'n1', version: 1, kind: 'erp_business_sale_order', data: {} };
const delivery = rec('dl1', 'sale_delivery', { code: 'DL-1', customer: { name: '客户甲' }, title: '首批交付' }, 3);
const renderForm = (kind: SalesKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<SalesForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};

describe('SalesForm', () => {
  it('creates a sales order with goods and service lines', async () => {
    const calls = mockApi((_u, body) => (body ? saved : undefined));
    const onSaved = renderForm('sale_order');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('销售订单名称'), '年度纸张');
    change(within(form).getByLabelText('客户'), 'cu1');
    change(within(form).getByLabelText('组织'), 'org1');
    const first = within(form).getByRole('group', { name: '业务明细 1' });
    change(within(first).getByLabelText('销售品目'), 'it1');
    change(within(first).getByLabelText('出库仓库'), 'wh1');
    change(within(first).getByLabelText('未税单价（元）'), '10');
    fireEvent.click(within(form).getByRole('button', { name: '增加明细' }));
    const second = within(form).getByRole('group', { name: '业务明细 2' });
    change(within(second).getByLabelText('销售类型'), 'service');
    expect(within(second).queryByLabelText('销售品目')).toBeNull();
    expect((within(second).getByLabelText('计量单位') as HTMLInputElement).value).toBe('项');
    change(within(second).getByLabelText('服务内容'), '安装');
    change(within(second).getByLabelText('未税单价（元）'), '50');
    change(within(second).getByLabelText('税额比例（%）'), '6');
    change(within(form).getByLabelText('办理说明'), '客户下单');
    fireEvent.click(within(form).getByRole('button', { name: '保存记录' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/sale_order');
    expect(post.body).toMatchObject({ version: 0, reason: '客户下单', fields: {
      title: '年度纸张', customer_id: 'cu1', references: { organization: 'org1', supplier: null },
      lines: [{ line_type: 'goods', item_id: 'it1', warehouse_id: 'wh1', quantity: '1', unit_price: '10', tax_rate: '0' },
        { line_type: 'service', description: '安装', unit: '项', quantity: '1', unit_price: '50', tax_rate: '6' }],
    } });
    expect((post.body as { fields: { lines: object[] } }).fields.lines[1]).not.toHaveProperty('item_id');
  });

  it('delivers order lines with stock lots and drops zero quantities', async () => {
    const order = rec('o1', 'sale_order', { code: 'SO-1', title: '纸张', lines: [
      { id: 'ol1', item_name: '纸张', line_type: 'goods', item_id: 'it1', warehouse_id: 'wh1', quantity: '10', unit: '箱' },
      { id: 'ol2', item_name: '安装', line_type: 'service', quantity: '1', unit: '项' }] });
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/record/o1')) return { record: order };
      if (url.includes('/summary?')) return { stock: [{ lot_id: 'lot1', item_id: 'it1', warehouse_id: 'wh1', source_codes: ['RC-1'], quantity: '8', unit: '箱' },
        { lot_id: 'lot0', item_id: 'it1', warehouse_id: 'wh1', source_codes: ['RC-0'], quantity: '0', unit: '箱' }] };
      return undefined;
    });
    const onSaved = renderForm('sale_delivery', { order });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).getByText('来源订单 SO-1 · 纸张')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '加入本次交付' }));
    expect(await within(form).findByText('请选择订单明细。')).toBeTruthy();
    for (const id of ['ol1', 'ol2']) {
      change(within(form).getByLabelText('增加订单明细'), id);
      fireEvent.click(within(form).getByRole('button', { name: '加入本次交付' }));
      await within(form).findByRole('group', { name: '业务明细 ' + (id === 'ol1' ? 1 : 2) });
    }
    const goods = within(form).getByRole('group', { name: '业务明细 1' });
    expect([...(within(goods).getByLabelText('出库库存批次') as HTMLSelectElement).options].map((o) => o.textContent)).toEqual(['请选择', 'RC-1 · 8 箱']);
    change(within(goods).getByLabelText('本次数量'), '3');
    change(within(goods).getByLabelText('出库库存批次'), 'lot1');
    change(within(form).getByLabelText('签收或验收凭据编号'), 'QS-1');
    change(within(form).getByLabelText('办理说明'), '首批交付');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { order_id: 'o1', delivery_reference: 'QS-1',
      lines: [{ order_line_id: 'ol1', quantity: '3', lot_id: 'lot1' }] } });
    expect((calls.find((c) => c.body)!.body as { fields: { lines: object[] } }).fields.lines).toHaveLength(1);
  });

  it('registers an invoice from the seeded delivery basis', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/sale-delivery-basis/dl1')) return { billable_lines: [{ delivery_id: 'dl1', delivery_line_id: 'dli1', item_name: '纸张', delivery_code: 'DL-1', available_quantity: '5' }] };
      return { items: [] };
    });
    const onSaved = renderForm('sale_invoice', { delivery });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(await within(form).findByText('纸张 · DL-1 · 未开票部分 · 可办数量 5')).toBeTruthy();
    expect(within(form).getByRole('option', { name: 'DL-1 · 客户甲 · 首批交付' })).toBeTruthy();
    change(within(form).getByLabelText('本次数量'), '5');
    change(within(form).getByLabelText('已开具发票或结算单号'), 'INV-9');
    change(within(form).getByLabelText('办理说明'), '登记发票');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { invoice_number: 'INV-9', lines: [{ delivery_id: 'dl1', delivery_line_id: 'dli1', quantity: '5' }] } });
  });

  it('refuses a delivery with nothing left to return', async () => {
    mockApi((url) => (url.includes('/sale-delivery-basis/') ? { return_options: [] } : { items: [delivery] }));
    renderForm('sale_return');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('增加交付来源'), 'dl1');
    fireEvent.click(within(form).getByRole('button', { name: '读取可办明细' }));
    expect(await within(form).findByText('该交付当前没有可办数量，请核对已有发票、退回和待审批记录。')).toBeTruthy();
  });

  it('collects against a delivery and fills the outstanding amount', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.endsWith('/sale-delivery-basis/dl1')) return { delivery, receivable: { outstanding: '120.00', refund_due: '0.00' } };
      if (url.includes('/documents/sale_delivery')) return { items: [delivery] };
      return { items: [] };
    });
    const onSaved = renderForm('sale_collection');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('对应交付应收'), 'dl1');
    expect(await within(form).findByText('应收未收 120.00 元 · 待退款 0.00 元')).toBeTruthy();
    expect((within(form).getByLabelText('本次分配金额（元）') as HTMLInputElement).value).toBe('120.00');
    expect((within(form).getByLabelText('实际资金银行科目') as HTMLSelectElement).value).toBe('1002');
    change(within(form).getByLabelText('办理说明'), '客户回款');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { direction: 'receipt', bank_account: '1002', correction_of: null,
      allocations: [{ delivery_id: 'dl1', delivery_version: 3, amount: '120.00', refund_of: null }] } });
  });

  it('refunds against an original receipt after switching direction', async () => {
    const receipt = rec('cr1', 'sale_collection', { code: 'CR-1', direction: 'receipt', bank_reference: 'BR-1', allocations: [{ delivery_id: 'dl1' }] });
    mockApi((url) => {
      if (url.endsWith('/sale-delivery-basis/dl1')) return { delivery, receivable: { outstanding: '0.00', refund_due: '30.00' } };
      if (url.includes('/documents/sale_delivery')) return { items: [delivery] };
      if (url.includes('/documents/sale_collection')) return { items: [receipt] };
      return { items: [] };
    });
    renderForm('sale_collection');
    const form = await screen.findByRole('form', { name: '表单' });
    change(within(form).getByLabelText('资金方向'), 'refund');
    change(within(form).getByLabelText('对应交付应收'), 'dl1');
    await waitFor(() => expect((within(form).getByLabelText('本次分配金额（元）') as HTMLInputElement).value).toBe('30.00'));
    expect(within(form).getByRole('option', { name: 'CR-1 · BR-1' })).toBeTruthy();
  });

  it('refunds a customer advance and resolves the correction code', async () => {
    const advance = rec('ad1', 'sale_advance', { code: 'AD-1', customer: { id: 'cu1', name: '客户甲' }, references: { organization: { id: 'org1' } } }, 2);
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('status=cancelled')) return { items: [rec('old', 'sale_advance', { code: 'AD-0' })] };
      return { items: [] };
    });
    const onSaved = renderForm('sale_advance', { advance, direction: 'refund' });
    const form = await screen.findByRole('form', { name: '表单' });
    expect((within(form).getByLabelText('办理方向') as HTMLSelectElement).value).toBe('refund');
    expect((within(form).getByLabelText('客户') as HTMLSelectElement).value).toBe('cu1');
    expect((within(form).getByLabelText('组织') as HTMLSelectElement).value).toBe('org1');
    expect(within(form).queryByRole('group')).toBeNull();
    change(within(form).getByLabelText('本次金额（元）'), '20');
    change(within(form).getByLabelText('更正的原客户预收登记编号（可选）'), 'AD-0');
    change(within(form).getByLabelText('办理说明'), '退回预收');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { direction: 'refund', customer_id: 'cu1', total: '20', advance_id: 'ad1', advance_version: 2,
      correction_of: 'old', references: { organization: 'org1' } } });
  });

  it('awards a quotation into an order draft', async () => {
    const calls = mockApi((_u, body) => (body ? saved : undefined));
    const quotation = rec('q1', 'sale_quotation', { code: 'SQ-1', title: '年度报价', valid_until: '2027-01-31', lines: [{ id: 'x' }] }, 4);
    const onSaved = renderForm('sale_quotation_award', { row: quotation });
    const form = await screen.findByRole('form', { name: '表单' });
    expect(within(form).getByText('来源销售报价：SQ-1 · 年度报价')).toBeTruthy();
    expect((within(form).getByLabelText('计划交付日期') as HTMLInputElement).value).toBe('2027-01-31');
    change(within(form).getByLabelText('办理说明'), '客户确认');
    fireEvent.submit(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/sale_quotation/q1/actions/award');
    expect(post.body).toMatchObject({ version: 4, fields: { expected_date: '2027-01-31' } });
    expect(Object.keys((post.body as { fields: object }).fields)).toEqual(['order_date', 'expected_date']);
  });

  it('changes an order from its snapshot and shows a server refusal', async () => {
    const order = rec('o1', 'sale_order', { code: 'SO-1', title: '纸张', expected_date: '2027-02-01', lines: [{ id: 'ol1', line_type: 'goods', item_id: 'it1', warehouse_id: 'wh1', quantity: '10', unit_price: '5', tax_rate: '13' }] }, 6);
    const calls = mockApi((_u, body) => (body ? new Response(JSON.stringify({ detail: '订单已有更新版本' }), { status: 409 }) : undefined));
    renderForm('sale_order_change', { order });
    const form = await screen.findByRole('form', { name: '表单' });
    expect((within(form).getByLabelText('变更后销售名称') as HTMLInputElement).value).toBe('纸张');
    change(within(form).getByLabelText('本次数量'), '8');
    change(within(form).getByLabelText('办理说明'), '减少数量');
    fireEvent.submit(form);
    expect(await within(form).findByText('订单已有更新版本')).toBeTruthy();
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { order_id: 'o1', source_version: 6, expected_date: '2027-02-01',
      lines: [{ id: 'ol1', item_id: 'it1', quantity: '8', unit_price: '5', tax_rate: '13' }] } });
  });
});
