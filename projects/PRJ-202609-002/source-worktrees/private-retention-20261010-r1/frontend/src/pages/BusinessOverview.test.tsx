import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BusinessOverview } from './BusinessOverview';

const summary = {
  date_from: '2026-01-01', date_to: '2026-12-31',
  metrics: { outstanding: '1200.5', refund_due: '0', stock_value: '300', employee_advance_outstanding: '10', employee_advance_difference: '0', employee_advance_source_problems: 0 },
  pending: { bill: 2, payment: 0 },
  payables: [{ id: 'bill1', code: 'AP-1', supplier: '测试供应商', due_date: '2026-12-01', settlement: '0', outstanding: '1200.5', refund_due: '0' }],
  stock: [{ item_name: '螺丝', warehouse_name: '一号仓', source_codes: ['RK-1'], quantity: '0.000000', value: '0.00', problems: [] }],
  trial_balance: { accounts: [{ account: '1001', name: '库存现金', opening: '0', debit: '10', credit: '0', closing: '10' }] },
  purchase_chain: { items: [{ order_id: 'o1', order_code: 'PO-1', stage: '已收货', journal_ids: { receipt: 'J-1', bills: ['J-2'] },
    journal_source_versions: { receipt: [{ journal_id: 'J-1', version: 3 }] }, source_versions: { order: { code: 'PO-1', version: 2 } }, problems: [] }] },
  grni_reconciliation: { items: [{ receipt_id: 'r1', receipt_line_id: 'l1', receipt_code: 'RK-1', problems: ['暂估未核销'] }] },
  financial_statements: { basis: '管理口径', scope_note: '全账套', profit_basis: '收支口径', policy_note: '政策说明', bank_basis: '银行口径',
    balance_sheet: { rows: [], opening: { assets: '1' }, closing: { assets: '2' } }, profit_loss: { rows: [], period: {}, year_to_date: {} },
    bank: { accounts: [], movements: [{ posting_date: '2026-03-01', account: '1002', account_name: '银行', source_code: 'SK-1', source_id: 's1', journal_id: 'j1', journal_code: 'PZ-1', inflow: '5', outflow: '0', balance: '5' }] } },
  native_inventory: { available: true, items: [{ id: 'n1', code: 'HC-1', title: '纸', unit: '包', adjustment_status: '待形成ERP调整', count_status: 'resolved' }] },
  period_sources: { month: '2026-12' },
  financial_close_integrity: { problem_count: 0, trial_balanced: true, month: '2026-12' },
  employee_advance_source_integrity: { items: [{ kind: 'unmapped', code: 'OLD-1', loan_id: 'loan1', status: '待核对' }] },
  voucher_gl_integrity: { items: [{ journal_id: 'j9', journal_code: 'PZ-9', posting_date: '2026-02-01', source_code: 'AP-1', debit: '1', credit: '1', problems: [] }] },
};

function mockApi() {
  const gets: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    gets.push(url);
    if (url.includes('/purchase-chain/o1?')) return new Response(JSON.stringify({ date_from: '2026-01-01', date_to: '2026-12-31', item: {
      order_code: 'PO-1', requisition_code: 'REQ-1', receipt_quantity: '2', returned_quantity: '0', net_receipt_quantity: '2', billed_quantity: '1',
      bill_codes: ['AP-1', 'AP-2'], journal_ids: { receipt: 'J-1', bills: ['J-2'] }, journal_source_versions: { receipt: { journal_id: 'J-1', version: 3 }, bills: [{ version: null }] },
      source_versions: { order: { code: 'PO-1', version: 2 }, bills: [{ id: 'b1' }] }, stage: '已开票', problems: null } }));
    if (url.includes('/financial-close-integrity/2026-12?')) return new Response(JSON.stringify({ date_from: '2026-01-01', date_to: '2026-12-31', basis: '外层依据', item: {
      month: '2026-12', basis: '结账只读重建', trial_balanced: true, period_ready: false, statement_difference: '0.00', profit_close_count: 1,
      bank_reconciliation: { matched: 2 }, problems: ['银行未核对'] } }));
    if (url.includes('/voucher-gl-integrity/detail/j9')) return new Response(JSON.stringify({ basis: '凭证只读重建', item: { journal_code: 'PZ-9' } }));
    if (url.includes('/summary?')) return new Response(JSON.stringify(summary));
    return new Response('{}');
  }));
  return gets;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const initial = { dateFrom: '2026-01-01', dateTo: '2026-12-31', filters: {} };

describe('BusinessOverview', () => {
  it('renders metrics, panels and routes links to the host', async () => {
    const gets = mockApi();
    const links = { open: vi.fn(), tab: vi.fn(), saveReport: vi.fn(), nativeInventoryAdjustment: vi.fn(), employeeAdvanceAdopt: vi.fn(), periodSources: vi.fn() };
    const onSummary = vi.fn();
    render(<BusinessOverview initial={initial} kindLabels={{ bill: '应付单' }} operator links={links} onSummary={onSummary} />);
    expect((await screen.findAllByText('1,200.50')).length).toBeGreaterThan(0);
    expect(gets[0]).toBe('/api/erp/office/business-core/summary?date_from=2026-01-01&date_to=2026-12-31');
    expect(onSummary).toHaveBeenCalledWith(summary);
    await waitFor(() => expect(links.periodSources).toHaveBeenCalledWith(expect.any(HTMLElement), { month: '2026-12' }));
    fireEvent.click(screen.getByRole('button', { name: '应付单 2 份' }));
    expect(links.tab).toHaveBeenCalledWith('bill');
    const payables = screen.getByRole('region', { name: '应付与退款核对' });
    fireEvent.click(within(payables).getByRole('button', { name: '查看' }));
    expect(links.open).toHaveBeenCalledWith('bill1');
    // zero-quantity stock without problems is hidden
    expect(within(screen.getByRole('region', { name: '库存批次' })).getByText('暂无符合条件的记录。')).toBeTruthy();
    const chain = screen.getByRole('region', { name: '采购连续链路' });
    expect(within(chain).getByText('J-1、J-2')).toBeTruthy();
    expect(within(chain).getByText('J-1：3')).toBeTruthy();
    expect(within(chain).getByText('订单：PO-1 v2')).toBeTruthy();
    expect(within(chain).getAllByRole('columnheader')).toHaveLength(39);
    expect(within(chain).getByRole('link', { name: '下载采购链路 Excel' }).getAttribute('href'))
      .toBe('/api/erp/office/business-core/purchase-chain/download/xlsx?date_from=2026-01-01&date_to=2026-12-31');
    const grni = screen.getByRole('region', { name: '收货暂估核对' });
    expect(within(grni).getByRole('link', { name: 'JSON' }).getAttribute('href')).toBe('/api/erp/office/business-core/grni-reconciliation/detail/r1%3Al1?date_to=2026-12-31');
    const bank = screen.getByRole('region', { name: '银行账面收付' });
    fireEvent.click(within(bank).getByRole('button', { name: '查看凭证' }));
    expect(links.open).toHaveBeenCalledWith('j1');
    fireEvent.click(within(screen.getByRole('region', { name: '原生耗材库存与盘点' })).getByRole('button', { name: '办理ERP调整' }));
    expect(links.nativeInventoryAdjustment).toHaveBeenCalledWith('n1');
    const close = screen.getByRole('region', { name: '财务结账完整性' });
    fireEvent.click(within(close).getByRole('button', { name: '保存管理报表与期末依据' }));
    expect(links.saveReport).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '采用旧借款' }));
    expect(links.employeeAdvanceAdopt).toHaveBeenCalledWith('loan1');
    expect(screen.queryByRole('region', { name: '其他费用预算来源' })).toBeNull();
  });

  it('opens an integrity object detail under its panel', async () => {
    const gets = mockApi();
    render(<BusinessOverview initial={initial} />);
    const panel = await screen.findByRole('region', { name: '凭证与总账完整性' });
    fireEvent.click(within(panel).getByRole('button', { name: '查看详情' }));
    expect(await within(panel).findByText('凭证只读重建')).toBeTruthy();
    expect(gets).toContain('/api/erp/office/business-core/voucher-gl-integrity/detail/j9?date_from=2026-01-01&date_to=2026-12-31');
    expect(screen.queryByRole('button', { name: '采用旧借款' })).toBeNull();
  });

  it('opens a chain reconstruction under its panel with snapshot downloads', async () => {
    const gets = mockApi();
    render(<BusinessOverview initial={initial} />);
    const panel = await screen.findByRole('region', { name: '采购连续链路' });
    fireEvent.click(within(panel).getByRole('button', { name: '查看链路' }));
    const detail = await within(panel).findByRole('region', { name: '采购订单链路 · PO-1' });
    expect(gets).toContain('/api/erp/office/business-core/purchase-chain/o1?date_from=2026-01-01&date_to=2026-12-31');
    const row = (name: string) => within(detail).getByRole('rowheader', { name }).nextElementSibling?.textContent;
    expect(row('采购需求')).toBe('REQ-1');
    expect(row('供应商报价')).toBe('无报价');
    expect(row('应付发票')).toBe('AP-1、AP-2');
    expect(row('订单变更')).toBe('—');
    expect(row('收货 / 退货 / 净收 / 开票数量')).toBe('2 / 0 / 2 / 1');
    expect(row('总账凭证')).toBe('J-1、J-2');
    expect(row('凭证来源版本')).toBe('J-1：3、未记账：历史缺来源版本');
    expect(row('来源版本快照')).toBe('PO-1：2、b1：历史缺来源版本');
    expect(row('待核对')).toBe('当前可核对');
    expect(within(detail).getByText('按采购需求、报价、订单、收货库存、退货、应付、付款和总账凭证只读重建。')).toBeTruthy();
    expect(within(detail).getByRole('link', { name: '下载 Excel' }).getAttribute('href'))
      .toBe('/api/erp/office/business-core/purchase-chain/o1/download/xlsx?date_from=2026-01-01&date_to=2026-12-31');
    fireEvent.click(within(detail).getByRole('button', { name: '收起链路明细' }));
    expect(within(panel).queryByRole('region', { name: '采购订单链路 · PO-1' })).toBeNull();
  });

  it('opens the financial close detail for the summary month', async () => {
    const gets = mockApi();
    render(<BusinessOverview initial={initial} />);
    const panel = await screen.findByRole('region', { name: '财务结账完整性' });
    fireEvent.click(within(panel).getByRole('button', { name: '查看结账明细' }));
    const detail = await within(panel).findByRole('region', { name: '财务结账完整性 · 2026-12' });
    expect(gets).toContain('/api/erp/office/business-core/financial-close-integrity/2026-12?date_from=2026-01-01&date_to=2026-12-31');
    const row = (name: string) => within(detail).getByRole('rowheader', { name }).nextElementSibling?.textContent;
    expect(row('期末来源')).toBe('待处理');
    expect(row('银行核对')).toBe('{"matched":2}');
    expect(row('结转凭证来源版本')).toBe('历史缺来源版本');
    expect(row('待核对')).toBe('银行未核对');
    expect(within(detail).getByText('结账只读重建')).toBeTruthy();
  });

  it('queries a new period with filters and tells the host', async () => {
    const gets = mockApi();
    const onQuery = vi.fn();
    render(<BusinessOverview initial={initial} onQuery={onQuery}
      masters={{ organization: [], supplier: [{ id: 's1', code: 'S1', name: '旧供应商', status: 'inactive' }], project: [], cost_center: [] }} />);
    await screen.findAllByText('1,200.50');
    expect(screen.getByRole('option', { name: 'S1 · 旧供应商（历史资料）' })).toBeTruthy();
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2026-06-01' } });
    fireEvent.change(screen.getByLabelText('供应商'), { target: { value: 's1' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(gets).toContain('/api/erp/office/business-core/summary?date_from=2026-06-01&date_to=2026-12-31&supplier=s1'));
    expect(onQuery).toHaveBeenCalledWith({ dateFrom: '2026-06-01', dateTo: '2026-12-31', filters: { supplier: 's1' } });
  });
});
