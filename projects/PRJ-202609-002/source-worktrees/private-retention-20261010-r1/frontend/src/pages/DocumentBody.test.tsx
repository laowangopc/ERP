import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import { DocumentBody } from './DocumentBody';

const rec = (kind: string, data: Record<string, unknown>) => ({ id: 'r', kind: 'erp_business_' + kind, version: 1, data: { code: 'X-1', ...data } });
afterEach(cleanup);

describe('DocumentBody', () => {
  it('labels a customer advance by its own direction only (no purchase payment wording)', () => {
    render(<DocumentBody record={rec('sale_advance', { status: 'posted', direction: 'receive' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText(/办理类型：客户预收登记/)).toBeTruthy();
    expect(screen.queryByText(/采购付款登记|供应商退款登记/)).toBeNull();
  });

  it('keeps the supplier payment direction wording for payments and the customer wording for collections', () => {
    render(<DocumentBody record={rec('payment', { direction: 'refund', allocations: [] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('办理类型：供应商退款登记')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('sale_collection', { direction: 'receipt', allocations: [] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('办理类型：客户收款登记')).toBeTruthy();
  });

  it('shows the quotation validity and advance application sources', () => {
    render(<DocumentBody record={rec('sale_quotation', {})} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('报价有效期至：待核对')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('sale_advance_apply', { advance_id: 'a1', delivery_code: 'D-1' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('原客户预收：a1 · 交付应收：D-1 · 预收版本 — · 交付版本 —')).toBeTruthy();
  });

  it('shows corrections, stock lines and the native count source', () => {
    render(<DocumentBody record={rec('bill_correction', { target_code: 'AP-1', target_version: 0, replacement_code: 'AP-2', reversal_journal_id: 'J-9' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('更正对象：AP-1 · 原版本 0')).toBeTruthy();
    expect(screen.getByText('更正结果：原发票已保留并冲销，替换发票 AP-2 已记账。')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('stock_document', { operation: 'transfer', native_stock_source: { stock_id: 'n1', count_id: 'c1', stock_version: 0, expected: 5, counted: 4, difference: -1 },
      lines: [{ item_name: '纸', warehouse_name: '一号仓', quantity: '2', unit: '包', item_version: 1, warehouse_version: 0 }] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('库存办理：调拨')).toBeTruthy();
    expect(screen.getByText('库存记录 n1 · 盘点 c1 · 原生版本 0 · 预期 5 · 实数 4 · 差异 -1')).toBeTruthy();
    expect(screen.getByRole('columnheader', { name: '调入仓库版本' })).toBeTruthy();
    expect(screen.getByText('1 / 0')).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: '品目或来源' })).toBeNull();
  });

  it('compares an order change line by line with its own total label', () => {
    render(<DocumentBody record={rec('order_change', { order_code: 'PO-1', effective_on: '2026-11-01', status: 'approved', totals: { total: '11' },
      order_snapshot: { data: { lines: [{ id: 'l1', item_name: '纸', quantity: '1', unit_price: '5', net: '5' }, { id: 'l2', item_name: '笔', quantity: '3', unit_price: '1', net: '3' }] } },
      lines: [{ id: 'l1', item_name: '纸', quantity: '2', unit_price: '5', net: '10' }] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('原订单 PO-1 · 变更日期 2026-11-01 · 审批已通过，原订单现按本次变更执行。')).toBeTruthy();
    expect(screen.getByText('移除未履约行')).toBeTruthy();
    expect(screen.getByText('变更后订单含税合计：11.00 元')).toBeTruthy();
  });

  it('renders payroll, budget, profit close and advance bodies', () => {
    render(<DocumentBody record={rec('payroll_accrual', { gross: '1000', net: '900', release_code: 'R-1', payroll_period: '2026-10' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('核准薪资汇总：R-1 · 工资月份 2026-10')).toBeTruthy();
    expect(within(screen.getByRole('row', { name: /应付工资净额/ })).getByText('900.00')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('profit_close', { month: '2026-10', result_account: '3103', result_account_name: '本年利润', profit: '1000', basis: '依据', lines: [] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('结转月份：2026-10 · 权益科目 3103 · 本年利润 · 结转净利润 1,000.00 元')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('purchase_advance', { direction: 'refund', order_code: 'PO-1', advance_code: 'YF-1', unused_refund: '3',
      applications: [{ application_code: 'HX-1', bill_code: 'AP-1', amount: '2' }] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('原采购预付款退回 · 原订单 PO-1 · 原预付款 YF-1')).toBeTruthy();
    expect(screen.getByText('本次未用款退回 3.00 元')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('asset_operation', { native_fields: { action: 'loan', occurred_on: '2026-11-02' } })} statusLabels={{}} actionLabels={{}}
      assetActionLabels={{ loan: '领用' }} />);
    expect(screen.getByText('资产办理：领用 · 2026-11-02')).toBeTruthy();
  });

  it('inserts the classic module section only for module kinds', () => {
    const moduleBody = (r: { kind: string }) => '<p>模块正文 ' + r.kind + '</p>';
    render(<DocumentBody record={rec('period_source_review', {})} statusLabels={{}} actionLabels={{}} moduleBody={moduleBody as never} />);
    expect(screen.getByText('模块正文 erp_business_period_source_review')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('native_cash_journal', { direction: 'receipt', native_party: '客户乙' })} statusLabels={{}} actionLabels={{}} moduleBody={moduleBody as never} />);
    expect(screen.queryByText(/模块正文/)).toBeNull();
    expect(screen.getByText('沿用的资金依据')).toBeTruthy();
    expect(screen.getByText(/收款 · 原对方 客户乙/)).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('journal', {})} statusLabels={{}} actionLabels={{}} moduleBody={moduleBody as never} />);
    expect(screen.queryByText(/模块正文/)).toBeNull();
  });
});
