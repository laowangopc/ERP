import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AssetForm, nextMonth, previousMonth, type AssetKind } from './AssetForm';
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
const masters = { organization: [{ id: 'org1', code: 'ORG', name: '总部', status: 'active' }], supplier: [{ id: 'sp1', code: 'S-1', name: '维修厂', status: 'active' }, { id: 'sp0', code: 'S-0', name: '旧厂', status: 'inactive' }], project: [], cost_center: [] };
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }, { data: { code: '6602', name: '管理费用' } }];
const common = { base: '/b', masters, historicalMasters: masters, accounts, defaultBank: '1002' };
const saved = { id: 'n1', version: 1, kind: 'erp_business_fixed_asset', data: {} };
const renderForm = (kind: AssetKind, extra: Record<string, unknown> = {}) => {
  const onSaved = vi.fn();
  render(<AssetForm {...common} kind={kind} kindLabel="表单" onSaved={onSaved} {...extra} />);
  return onSaved;
};
const reason = () => change(screen.getByLabelText('办理说明'), '资产办理');
const save = (label = '保存记录') => fireEvent.click(screen.getByRole('button', { name: label }));
const posted = (calls: { url: string; body: unknown }[]) => calls.filter((c) => c.body)[0] as { url: string; body: { fields: Record<string, unknown>; version: number } };

describe('month helpers', () => {
  it('step across years', () => {
    expect(nextMonth('2026-12')).toBe('2027-01');
    expect(previousMonth('2026-01-15')).toBe('2025-12');
  });
});

describe('AssetForm · 资产入账', () => {
  const summary = { stock: [{ lot_id: 'L1', item_id: 'it1', warehouse_id: 'wh1', item_name: '电脑', warehouse_name: '主仓', source_codes: ['RC-1'], quantity: '2', unit: '台' },
    { lot_id: 'L0', item_id: 'it1', warehouse_id: 'wh1', item_name: '电脑', warehouse_name: '主仓', source_codes: [], quantity: '0', unit: '台' }] };

  it('capitalises an available lot with the classic defaults', async () => {
    const calls = mockApi((url) => (url.includes('/summary') ? summary : saved));
    const onSaved = renderForm('asset_acquisition');
    const lot = await screen.findByLabelText('资本化库存批次');
    expect([...(lot as HTMLSelectElement).options].map((o) => o.textContent)).toEqual(['请选择', '电脑 · 主仓 · RC-1 · 可用 2 台']);
    expect(val(screen.getByLabelText('预计使用月数'))).toBe('36');
    expect(val(screen.getByLabelText('预计残值（元）'))).toBe('0.00');
    expect(val(screen.getByLabelText('开始折旧月份'))).toBe(nextMonth(new Date().toLocaleDateString('sv-SE').slice(0, 7)));
    change(lot, '0');
    change(screen.getByLabelText('资产编号'), 'FA-1');
    change(screen.getByLabelText('资产名称'), '笔记本');
    change(screen.getByLabelText('保管位置'), '三楼');
    change(screen.getByLabelText('组织'), 'org1');
    reason(); save();
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    const post = posted(calls);
    expect(post.url).toBe('/b/create/asset_acquisition');
    expect(post.body.fields).toMatchObject({ asset_code: 'FA-1', title: '笔记本', location: '三楼', serial: '', item_id: 'it1', warehouse_id: 'wh1', lot_id: 'L1',
      life_months: 36, residual_value: '0.00', references: { organization: 'org1', supplier: null } });
  });

  it('asks for a lot before saving', async () => {
    const calls = mockApi(() => summary);
    renderForm('asset_acquisition');
    await screen.findByLabelText('资本化库存批次');
    reason();
    fireEvent.submit(document.getElementById('asset-document')!);
    expect((await screen.findByRole('alert')).textContent).toContain('请选择资本化库存批次。');
    expect(calls.filter((c) => c.body)).toHaveLength(0);
  });
});

describe('AssetForm · 资产折旧', () => {
  const asset = (id: string, code: string, cost: string, residual = '0.00') => rec(id, 'fixed_asset', { code, title: '资产' + code, cost, residual_value: residual });

  it('offers only depreciable assets, finds more and saves the chosen ones', async () => {
    const calls = mockApi((url) => {
      if (url.includes('/documents/fixed_asset?') && url.includes('q=FA-3')) return { items: [asset('a3', 'FA-3', '50.00')] };
      if (url.includes('/documents/fixed_asset?')) return { items: [asset('a1', 'FA-1', '100.00'), asset('a2', 'FA-2', '10.00', '10.00')] };
      return saved;
    });
    renderForm('asset_depreciation');
    const list = await screen.findByLabelText('选择本次资产') as HTMLSelectElement;
    expect(calls[0].url).toBe('/b/documents/fixed_asset?status=active&limit=100&q=');
    expect([...list.options].map((o) => o.value)).toEqual(['a1']);
    change(screen.getByLabelText('查找资产'), 'FA-3');
    fireEvent.click(screen.getByRole('button', { name: '查找并加入可选资产' }));
    expect((await screen.findByText(/找到 1 件有可折旧金额的资产/)).textContent).toBeTruthy();
    expect([...list.options].map((o) => o.value)).toEqual(['a1', 'a3']);
    [...list.options].forEach((o) => { o.selected = true; });
    fireEvent.change(list);
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ month: previousMonth(), asset_ids: ['a1', 'a3'] });
  });
});

describe('AssetForm · 资产保管办理', () => {
  const card = { record: rec('fa1', 'fixed_asset', { code: 'FA-1', title: '笔记本' }, 2), native_asset: { id: 'nat1', version: 7, data: { location: '三楼' } } };
  const workers = { items: [{ id: 'e1', code: 'E01', name: '张三', version: 3 }] };
  const api = () => mockApi((url) => {
    if (url === '/b/record/fa1') return card;
    if (url.includes('/asset-employees') && url.includes('q=%E6%9D%8E')) return { items: [{ id: 'e2', code: 'E02', name: '李四', version: 5 }] };
    if (url.includes('/asset-employees')) return workers;
    return saved;
  });

  it('records a loan to a found employee at the current location', async () => {
    const calls = api();
    renderForm('asset_operation', { assetId: 'fa1' });
    expect(await screen.findByText('资产：FA-1 · 笔记本 · 当前位置 三楼')).toBeTruthy();
    expect(val(screen.getByLabelText('办理事项'))).toBe('locate');
    expect(val(screen.getByLabelText('新保管位置'))).toBe('');
    change(screen.getByLabelText('办理事项'), 'loan');
    expect(val(screen.getByLabelText('实际保管位置'))).toBe('三楼');
    change(screen.getByLabelText('查找在职人员'), '李');
    fireEvent.click(screen.getByRole('button', { name: '按工号或姓名查找' }));
    expect(await screen.findByText('找到 1 位在职人员。')).toBeTruthy();
    change(screen.getByLabelText('新保管人'), 'e2');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/create/asset_operation');
    expect(post.body.fields).toEqual({ asset_id: 'fa1', native_version: 7,
      native_fields: { action: 'loan', occurred_on: expect.any(String), employee_id: 'e2', employee_version: 5, location: '三楼' } });
  });

  it('sends only the fields of the chosen action', async () => {
    const calls = api();
    renderForm('asset_operation', { assetId: 'fa1' });
    change(await screen.findByLabelText('办理事项'), 'repair_finish');
    change(screen.getByLabelText('维修后状况'), 'damaged');
    change(screen.getByLabelText('实际维修费（元）'), '120.00');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields.native_fields).toEqual({ action: 'repair_finish', occurred_on: expect.any(String), outcome: 'damaged', amount: '120.00' });
  });

  it('edits a draft from its saved action fields', async () => {
    const calls = api();
    const row = rec('op1', 'asset_operation', { asset_id: 'fa1', native_fields: { action: 'repair_start', occurred_on: '2026-05-01', vendor: '维修厂', due: '2026-05-09', approval_reference: 'OK-1' } }, 3);
    renderForm('asset_operation', { row });
    expect(val(await screen.findByLabelText('维修服务商'))).toBe('维修厂');
    expect(val(screen.getByLabelText('预计完成日期'))).toBe('2026-05-09');
    reason(); save('保存修改');
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const post = posted(calls);
    expect(post.url).toBe('/b/record/asset_operation/op1/actions/edit');
    expect(post.body.fields.native_fields).toEqual({ action: 'repair_start', occurred_on: '2026-05-01', vendor: '维修厂', due: '2026-05-09', approval_reference: 'OK-1' });
  });
});

describe('AssetForm · 资产处置核销', () => {
  it('writes off with the recovery bank account', async () => {
    const calls = mockApi((url) => (url === '/b/record/fa1'
      ? { record: rec('fa1', 'fixed_asset', { code: 'FA-1', title: '笔记本' }), native_asset: { version: 9, data: { disposal: { recovery_amount: '80.00' } } } } : saved));
    renderForm('asset_disposal', { assetId: 'fa1' });
    expect(await screen.findByText('资产：FA-1 · 笔记本 · 实际处置回收款 80.00 元')).toBeTruthy();
    expect(val(screen.getByLabelText('回收款银行科目'))).toBe('1002');
    change(screen.getByLabelText('实际收款凭据编号（无回收款可留空）'), 'BK-9');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ asset_id: 'fa1', native_version: 9, bank_account: '1002', bank_reference: 'BK-9' });
  });
});

describe('AssetForm · 维修应付与付款', () => {
  it('books a repair payable from the chosen native repair', async () => {
    const calls = mockApi((url) => (url.includes('/asset-repair-sources')
      ? { items: [{ repair_id: 'r1', asset_code: 'FA-1', asset_title: '笔记本', vendor: '维修厂', cost: '120.00', repair_closed: '2026-05-10', asset_card_id: 'fa1', asset_card_version: 4 }] } : saved));
    renderForm('asset_repair_accrual', { repairId: 'r1' });
    expect(val(await screen.findByLabelText('原生资产维修来源'))).toBe('r1');
    expect(val(screen.getByLabelText('维修费用名称'))).toBe('资产维修费用');
    expect(screen.getByRole('option', { name: 'S-0 · 旧厂（历史资料）' })).toBeTruthy();
    change(screen.getByLabelText('供应商'), 'sp1');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ asset_id: 'fa1', asset_version: 4, repair_id: 'r1', supplier_id: 'sp1',
      references: { organization: null, supplier: 'sp1', project: null, cost_center: null }, invoice_date: null });
  });

  it('refunds against an original payment of the same payable', async () => {
    const calls = mockApi((url) => {
      if (url.includes('/documents/asset_repair_accrual?')) return { items: [rec('ac1', 'asset_repair_accrual', { code: 'RA-1', asset_code: 'FA-1', total: '120.00' }, 2), rec('ac2', 'asset_repair_accrual', { code: 'RA-2', asset_code: 'FA-2', total: '10.00' })] };
      if (url.includes('/documents/asset_repair_payment?')) return { items: [rec('p1', 'asset_repair_payment', { code: 'RP-1', asset_repair_accrual_id: 'ac1', direction: 'payment', amount: '120.00', posting_date: '2026-05-12' }),
        rec('p2', 'asset_repair_payment', { code: 'RP-2', asset_repair_accrual_id: 'ac2', direction: 'payment', amount: '10.00', posting_date: '2026-05-12' })] };
      return saved;
    });
    renderForm('asset_repair_payment', { accrualId: 'ac1', direction: 'refund' });
    expect(val(await screen.findByLabelText('办理类型'))).toBe('refund');
    expect(val(screen.getByLabelText('银行科目'))).toBe('1002');
    const originals = screen.getByLabelText('退款对应的原付款') as HTMLSelectElement;
    expect([...originals.options].map((o) => o.value)).toEqual(['', 'p1']);
    change(originals, 'p1');
    change(screen.getByLabelText('本次金额（元）'), '20.00');
    reason(); save();
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect(posted(calls).body.fields).toMatchObject({ source_id: 'ac1', source_version: 2, direction: 'refund', bank_account: '1002', amount: '20.00', original_payment_id: 'p1' });
  });

  it('shows the server refusal inline', async () => {
    mockApi((url) => (url.includes('/documents/asset_repair_accrual?') ? { items: [rec('ac1', 'asset_repair_accrual', { code: 'RA-1', asset_code: 'FA-1', total: '120.00' })] }
      : url.includes('/documents/') ? { items: [] } : new Response(JSON.stringify({ detail: '付款超过应付余额。' }), { status: 409 })));
    renderForm('asset_repair_payment', { accrualId: 'ac1' });
    change(await screen.findByLabelText('本次金额（元）'), '999.00');
    reason(); save();
    expect((await screen.findByRole('alert')).textContent).toContain('付款超过应付余额。');
  });
});
