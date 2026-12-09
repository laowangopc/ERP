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
    const links = { open: vi.fn(), tab: vi.fn(), chain: vi.fn(), financialClose: vi.fn(), saveReport: vi.fn(), nativeInventoryAdjustment: vi.fn(), employeeAdvanceAdopt: vi.fn(), periodSources: vi.fn() };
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
    fireEvent.click(within(chain).getByRole('button', { name: '查看链路' }));
    expect(links.chain).toHaveBeenCalledWith('purchase', 'o1');
    const grni = screen.getByRole('region', { name: '收货暂估核对' });
    expect(within(grni).getByRole('link', { name: 'JSON' }).getAttribute('href')).toBe('/api/erp/office/business-core/grni-reconciliation/detail/r1%3Al1?date_to=2026-12-31');
    const bank = screen.getByRole('region', { name: '银行账面收付' });
    fireEvent.click(within(bank).getByRole('button', { name: '查看凭证' }));
    expect(links.open).toHaveBeenCalledWith('j1');
    fireEvent.click(within(screen.getByRole('region', { name: '原生耗材库存与盘点' })).getByRole('button', { name: '办理ERP调整' }));
    expect(links.nativeInventoryAdjustment).toHaveBeenCalledWith('n1');
    const close = screen.getByRole('region', { name: '财务结账完整性' });
    fireEvent.click(within(close).getByRole('button', { name: '保存管理报表与期末依据' }));
    fireEvent.click(within(close).getByRole('button', { name: '查看结账明细' }));
    expect(links.saveReport).toHaveBeenCalled();
    expect(links.financialClose).toHaveBeenCalled();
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
