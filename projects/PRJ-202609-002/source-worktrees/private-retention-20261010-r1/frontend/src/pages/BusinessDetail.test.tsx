import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { BusinessDetail, detailActions, type Permissions, type RecordDetail } from './BusinessDetail';
import { createBridge } from '../bridge';

const actionLabels = { edit: '修改', submit: '提交审批', approve: '审批通过', request_void: '申请冲销', submit_x: '' };
const operator: Permissions = { operator: true, admin: false, businessUser: false, payrollAccess: false };
const employee: Permissions = { operator: false, admin: false, businessUser: true, payrollAccess: false };
const reviewer: Permissions = { operator: false, admin: false, businessUser: false, payrollAccess: false };

const detail = (kind: string, data: Record<string, unknown>, extra: Partial<RecordDetail> = {}): RecordDetail => ({
  record: { id: 'r-1', kind: 'erp_business_' + kind, version: 3, data: { code: 'X-1', ...data } },
  actions: [], related: [], history: [], originals: [], ...extra,
});
const labels = (d: RecordDetail, can: Permissions) => detailActions(d, can, actionLabels).map((x) => x.label);

afterEach(cleanup);

describe('detailActions', () => {
  it('maps server-offered actions first, with special void labels', () => {
    expect(labels(detail('order', { status: 'draft' }, { actions: ['edit', 'submit'] }), reviewer)).toEqual(['修改', '提交审批', '补充原件']);
    expect(labels(detail('native_cash_link', { status: 'posted' }, { actions: ['request_void'] }), reviewer)).toEqual(['申请撤销关联']);
    expect(labels(detail('obligation_conclusion', { status: 'posted' }, { actions: ['request_void'] }), reviewer)).toEqual(['申请撤销终结']);
    expect(labels(detail('order', { status: 'draft' }, { actions: ['unknown'] }), reviewer)).toEqual(['办理']);
  });

  it('offers follow-up documents by kind, status and role', () => {
    expect(labels(detail('requisition', { status: 'approved' }), employee)).toEqual(['录入供应商报价']);
    expect(labels(detail('requisition', { status: 'approved' }), reviewer)).toEqual([]);
    expect(labels(detail('requisition', { status: 'draft' }), employee)).toEqual([]);
    expect(labels(detail('order', { status: 'approved' }), operator)).toEqual(['申请订单变更', '申请采购预付款']);
    expect(labels(detail('order', { status: 'approved' }), employee)).toEqual(['申请订单变更']);
    expect(labels(detail('bill', { status: 'posted' }), operator)).toEqual(
      ['用原预付款核销', '申请付款', '登记退款申请', '申请应付更正', '登记非现金结算差额', '补充原件']);
    expect(labels(detail('bill', { status: 'posted' }), employee)).toEqual([]);
    expect(labels(detail('sale_delivery', { status: 'posted' }), operator)).toEqual(
      ['登记非现金结算差额', '登记销售发票', '登记销售退回', '登记客户收款', '登记客户退款', '用客户预收核销']);
    expect(labels(detail('sale_advance', { status: 'posted', direction: 'receive' }), operator)).toEqual(['核销客户预收', '登记原预收退款']);
    expect(labels(detail('sale_advance', { status: 'posted', direction: 'refund' }), operator)).toEqual([]);
  });

  it('carries the data-* values the classic handlers read', () => {
    const receipt = detailActions(detail('receipt', { status: 'posted' }), operator, actionLabels);
    expect(receipt.map((x) => [x.biz, x.data])).toEqual([['from-receipt', { kind: 'bill' }], ['from-receipt', { kind: 'return' }]]);
    const settlement = detailActions(detail('settlement_adjustment', { status: 'posted', target_id: 'b-9' }), reviewer, actionLabels);
    expect(settlement).toEqual([{ biz: 'open', label: '查看原结算单', data: { id: 'b-9' } }]);
  });

  it('limits payroll uploads to administrators and payroll links to payroll access', () => {
    const draft = detail('payroll_accrual', { status: 'draft' }, { actions: ['edit'] });
    expect(labels(draft, operator)).toEqual(['修改']);
    expect(labels(draft, { ...operator, admin: true })).toEqual(['修改', '补充原件']);
    expect(labels(detail('payroll_accrual', { status: 'posted' }), { ...operator, payrollAccess: true }))
      .toEqual(['申请薪资付款或收回', '查看原汇总审批']);
  });

  it('adds position-driven and source links', () => {
    expect(labels(detail('purchase_advance', { status: 'posted' }, { purchase_advance_position: { unused: '1.00' } }), operator))
      .toEqual(['核销原预付款', '登记原预付款退回']);
    expect(labels(detail('obligation_cash', { status: 'posted', native_obligation_id: 'n1' }, { cash_position: { advance: '5' } }), operator))
      .toEqual(['核销本笔预付或预收', '查看原公司往来']);
    expect(labels(detail('expense_accrual', { status: 'posted', native_claim_id: 'c1' }), reviewer)).toEqual(['查看原报销申请']);
  });
});

describe('BusinessDetail', () => {
  it('renders actions for delegation, the classic body, originals, related records and history', () => {
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{ bill: '应付发票', journal: '记账凭证' }}
      statusLabels={{ posted: '已记账' }} actionLabels={actionLabels} bodyHtml='<p class="business-total">单据总额：1,000.00 元</p>'
      detail={detail('bill', { status: 'posted' }, {
        originals: [{ id: 'f1', filename: '发票.pdf', reason: '原始发票' }, { error: '原件校验未通过' }],
        related: [{ id: 'j1', kind: 'erp_business_journal', version: 1, data: { code: 'JV-1', status: 'posted' } },
          { id: 's1', kind: 'erp_business_stock_move', version: 1, data: { code: 'SM-1' } }],
        history: [{ data: { subject_version: 2, action: 'edit', reason: '更正金额', actor: { display_name: '张三' } } }],
      })} />);
    expect(screen.getByRole('button', { name: '申请付款' }).getAttribute('data-direction')).toBe('pay');
    expect(document.querySelector('[data-body="react"]')?.textContent).toContain('X-1');  // bill body is React now
    expect(screen.queryByText('单据总额：1,000.00 元')).toBeNull();
    expect(screen.getByRole('link', { name: '发票.pdf' }).getAttribute('href')).toBe('/b/record/bill/r-1/originals/f1');
    expect(screen.getByText('原件校验未通过')).toBeTruthy();
    expect(screen.getByText('记账凭证')).toBeTruthy();
    expect(screen.getByText('库存流水')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: '查看' })[0].getAttribute('data-id')).toBe('j1');
    expect(screen.getByText('修改前第 2 版')).toBeTruthy();
    expect(screen.getByRole('button', { name: '查看修改前内容' }).getAttribute('data-index')).toBe('0');
  });
});

describe('BusinessDetail classic body', () => {
  it('keeps the classic HTML body and kind panels for kinds not migrated yet', () => {
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      bodyHtml='<p>凭证正文</p>' panelsHtml='<section><h3>额度核对</h3></section>'
      detail={detail('journal', { status: 'posted' })} />);
    expect(document.querySelector('[data-body="classic"]')?.textContent).toBe('凭证正文');
    expect(screen.getByText('额度核对')).toBeTruthy();
  });
});

describe('bridge', () => {
  it('keeps independent pages mounted and releases roots whose host was replaced', () => {
    const List = () => <p>列表</p>;
    const Drawer = () => <p>详情</p>;
    const bridge = createBridge({ list: List, drawer: Drawer });
    const content = document.createElement('div');
    const dialog = document.createElement('div');
    document.body.append(content, dialog);
    bridge.mount('list', content);
    bridge.mount('drawer', dialog);
    expect(bridge.mounted().sort()).toEqual(['drawer', 'list']);
    dialog.innerHTML = '<p>别的对话框</p>'; // legacy openDialog replaced the body
    bridge.mount('list', content);
    expect(bridge.mounted()).toEqual(['list']);
    bridge.unmount();
    expect(bridge.mounted()).toEqual([]);
    content.remove(); dialog.remove();
  });
});
