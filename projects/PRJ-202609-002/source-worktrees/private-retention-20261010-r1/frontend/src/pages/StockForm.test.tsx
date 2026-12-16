import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { StockForm, type NativeInventory, type StockKind } from './StockForm';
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
const named = (id: string, code: string, name: string) => ({ id, data: { code, name } });
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部' }], supplier: [], project: [], cost_center: [] };
const common = { base: '/b', items: [named('it1', 'I-1', '纸张')], warehouses: [named('wh1', 'W-1', '主仓'), named('wh2', 'W-2', '分仓')], masters };
const lot = (lot_id: string, quantity: string, extra: Record<string, unknown> = {}) => ({ lot_id, item_id: 'it1', warehouse_id: 'wh1', item_name: '纸张', warehouse_name: '主仓', source_codes: ['RC-1'], quantity, unit: '箱', ...extra });
const summary = { stock: [lot('L1', '5.000000'), lot('L0', '0.000000')] };
const saved = { id: 'n1', version: 1, kind: 'erp_business_stock_document', data: {} };
const api = () => mockApi((url) => (url.includes('/summary') ? summary : saved));
const renderForm = (kind: StockKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<StockForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};
const reason = () => change(screen.getByLabelText('办理说明'), '月度领用');
const save = (label = '保存记录') => fireEvent.click(screen.getByRole('button', { name: label }));
const posted = (calls: { url: string; body: unknown }[]) => calls.filter((c) => c.body)[0] as { url: string; body: { fields: Record<string, unknown>; version: number } };

describe('StockForm · 库存单', () => {
  it('issues from an available lot, offering only lots with stock', async () => {
    const calls = api();
    const onSaved = renderForm('stock_document');
    const line = await screen.findByRole('group', { name: '业务明细 1' });
    const lotSelect = within(line).getByLabelText('可用库存批次');
    expect(within(lotSelect).getAllByRole('option').map((o) => o.textContent)).toEqual(['请选择', '纸张 · 主仓 · RC-1 · 5.000000 箱']);
    expect(calls[0].url).toMatch(/^\/b\/summary\?date_from=\d{4}-01-01&date_to=\d{4}-\d{2}-\d{2}$/);
    change(lotSelect, '0');
    change(within(line).getByLabelText('办理数量'), '2');
    change(screen.getByLabelText('组织'), 'org1');
    reason(); save();
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    const post = posted(calls);
    expect(post.url).toBe('/b/create/stock_document');
    expect(post.body.fields).toMatchObject({ operation: 'issue', references: { organization: 'org1', supplier: null },
      lines: [{ item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L1', quantity: '2' }] });
  });

  it('asks for a lot before saving an outgoing line', async () => {
    const calls = api();
    renderForm('stock_document');
    await screen.findByRole('group', { name: '业务明细 1' });
    reason();
    fireEvent.submit(document.getElementById('stock-document')!);
    expect((await screen.findByRole('alert')).textContent).toContain('请选择可用库存批次。');
    expect(calls.filter((c) => c.body)).toHaveLength(0);
  });

  it('switching to 盘盈 resets the lines to item, warehouse and unit cost', async () => {
    const calls = api();
    renderForm('stock_document');
    await screen.findByRole('group', { name: '业务明细 1' });
    fireEvent.click(screen.getByRole('button', { name: '增加明细' }));
    expect(screen.getAllByRole('group', { name: /业务明细/ })).toHaveLength(2);
    change(screen.getByLabelText('办理类型'), 'gain');
    const line = screen.getByRole('group', { name: '业务明细 1' });
    expect(screen.getAllByRole('group', { name: /业务明细/ })).toHaveLength(1);
    change(within(line).getByLabelText('品目'), 'it1');
    change(within(line).getByLabelText('入库仓库'), 'wh2');
    change(within(line).getByLabelText('单位账面成本（元，可填零）'), '3.5');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const fields = posted(calls).body.fields as { operation: string; lines: Record<string, unknown>[] };
    expect(fields.operation).toBe('gain');
    expect(fields.lines).toEqual([expect.objectContaining({ item_id: 'it1', warehouse_id: 'wh2', quantity: '1', unit_cost: '3.5' })]);
  });

  it('edits a transfer draft with its saved lot and destination', async () => {
    const calls = api();
    const row = rec('s1', 'stock_document', { operation: 'transfer', posting_date: '2026-03-01', references: { organization: { id: 'org1' } },
      lines: [{ id: 'ln1', item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L1', quantity: '1.5', to_warehouse_id: 'wh2' }] }, 4);
    renderForm('stock_document', { row });
    const line = await screen.findByRole('group', { name: '业务明细 1' });
    expect(val(within(line).getByLabelText('可用库存批次'))).toBe('0');
    expect(val(within(line).getByLabelText('调入仓库'))).toBe('wh2');
    expect(val(screen.getByLabelText('记账日期'))).toBe('2026-03-01');
    reason(); save('保存修改');
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/record/stock_document/s1/actions/edit');
    expect(post.body.version).toBe(4);
    expect(post.body.fields).toMatchObject({ posting_date: '2026-03-01', references: { organization: 'org1' },
      lines: [{ id: 'ln1', lot_id: 'L1', quantity: '1.5', to_warehouse_id: 'wh2' }] });
  });

  it('shows the server refusal inline', async () => {
    mockApi((url) => (url.includes('/summary') ? summary : new Response(JSON.stringify({ detail: '库存不足。' }), { status: 409 })));
    renderForm('stock_document');
    const line = await screen.findByRole('group', { name: '业务明细 1' });
    change(within(line).getByLabelText('可用库存批次'), '0');
    reason(); save();
    expect((await screen.findByRole('alert')).textContent).toContain('库存不足。');
  });
});

describe('StockForm · 库存单更正', () => {
  const source = rec('st1', 'stock_document', { code: 'ST-7', operation: 'issue', posting_date: '2026-02-10', references: {},
    lines: [{ id: 'a', item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L0', quantity: '2' }] }, 3);

  it('corrects a posted document, keeping lots that are now empty', async () => {
    const calls = api();
    renderForm('stock_correction', { stock: source });
    expect(await screen.findByText('原库存单：ST-7 · 领用出库')).toBeTruthy();
    expect(screen.queryByLabelText('办理类型')).toBeNull();
    const line = screen.getByRole('group', { name: '业务明细 1' });
    expect(val(within(line).getByLabelText('可用库存批次'))).toBe('1');
    change(within(line).getByLabelText('办理数量'), '1');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/create/stock_correction');
    expect(post.body.fields).toMatchObject({ stock_id: 'st1', stock_version: 3, operation: 'issue', posting_date: '2026-02-10',
      lines: [{ id: 'a', lot_id: 'L0', quantity: '1' }] });
  });

  it('edits a correction draft against its retained source document', async () => {
    const calls = api();
    const row = rec('c1', 'stock_correction', { code: 'SC-1', target_id: 'st1', target_version: 3, target_code: 'ST-7', operation: 'issue',
      posting_date: '2026-02-11', references: {}, lines: [{ id: 'a', item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L1', quantity: '1' }] }, 2);
    renderForm('stock_correction', { row });
    expect(await screen.findByText('原库存单：ST-7 · 领用出库')).toBeTruthy();
    reason(); save('保存修改');
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/record/stock_correction/c1/actions/edit');
    expect(post.body.version).toBe(2);
    expect(post.body.fields).toMatchObject({ stock_id: 'st1', stock_version: 3, posting_date: '2026-02-11' });
  });
});

describe('StockForm · 原生盘点调整', () => {
  const count = (difference: string): NativeInventory => ({ id: 'nat1', version: 6, code: 'I-1', title: '纸张', location: '主仓', unit: '箱',
    count_id: 'cnt1', count_on: '2020-01-05', count_expected: '10', counted: String(10 + Number(difference)), count_difference: difference,
    count_status: 'resolved', adjustment_status: '待形成ERP调整' });

  it('turns a shortage into a loss on the only available lot', async () => {
    const calls = api();
    renderForm('native_inventory_adjustment', { inventory: count('-2.5') });
    expect(await screen.findByText(/原生盘点：I-1 · 纸张 · 2020-01-05 · 盘点 10 \/ 7.5 箱，差异 -2.5 箱/)).toBeTruthy();
    expect(val(screen.getByLabelText('ERP品目'))).toBe('it1');
    expect(val(screen.getByLabelText('ERP仓库'))).toBe('wh1');
    expect(val(screen.getByLabelText('对应库存批次'))).toBe('L1');
    expect(screen.queryByLabelText('盘盈单位成本（元）')).toBeNull();
    expect(screen.queryByRole('button', { name: '增加明细' })).toBeNull();
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/inventory-adjustments');
    expect(post.body.fields).toMatchObject({ operation: 'loss', posting_date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/),
      native_stock_source: { stock_id: 'nat1', stock_version: 6, count_id: 'cnt1', expected: '10', counted: '7.5', difference: '-2.5' },
      lines: [{ id: 'native-count-adjustment', item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L1', quantity: '2.500000' }] });
  });

  it('turns a surplus into a gain with a lot reference and unit cost', async () => {
    const calls = api();
    const inventory = { ...count('3'), count_on: '2999-01-01' };
    renderForm('native_inventory_adjustment', { inventory });
    expect(val(await screen.findByLabelText('调整记账日期'))).toBe('2999-01-01');
    expect(val(screen.getByLabelText('盘盈单位成本（元）'))).toBe('0.00');
    change(screen.getByLabelText('对应库存批次'), 'NEW-LOT');
    change(screen.getByLabelText('盘盈单位成本（元）'), '1.2');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ operation: 'gain', posting_date: '2999-01-01',
      lines: [{ lot_id: 'NEW-LOT', unit_cost: '1.2', quantity: '3.000000' }] });
  });
});
