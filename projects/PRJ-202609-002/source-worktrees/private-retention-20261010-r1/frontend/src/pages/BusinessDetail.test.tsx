import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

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
      statusLabels={{ posted: '已记账' }} actionLabels={actionLabels}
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
    expect(screen.getByRole('button', { name: '查看修改前内容' }).getAttribute('data-biz')).toBeNull();
  });
});

describe('BusinessDetail body and panels', () => {
  it('renders every kind body in React and the kind panels', () => {
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      detail={detail('budget', { status: 'approved', month: '2026-11', purpose: 'purchase', lines: [{ title: '行政', amount: '1000', references: {} }] }, { budget_position: { basis: '按月控制', limit: '1000', used: '400', remaining: '600',
        lines: [{ title: '行政', references: { project: { name: '项目甲' } }, limit: '1000', used: '400', remaining: '600' }],
        sources: [{ source_id: 'src1', source_code: 'PO-1', source_date: '2026-11-01', allocation_title: '行政', reserved: '0', recognized: '400', amount: '400', basis: '已入账' }] } } as Partial<RecordDetail>)} />);
    expect(document.querySelector('[data-body="classic"]')).toBeNull();
    expect(screen.getByText('预算月份：2026-11 · 采购承诺')).toBeTruthy();
    expect(screen.getByText('额度核对')).toBeTruthy();
    expect(screen.getByText('总额 1,000.00 元 · 当前占用 400.00 元 · 可用 600.00 元')).toBeTruthy();
    expect(screen.getByText('项目甲')).toBeTruthy();
    expect(screen.getByRole('button', { name: '查看原单' }).getAttribute('data-id')).toBe('src1');
  });

  it('shows stock movement and native asset ledger panels', () => {
    render(<BusinessDetail base="/b" permissions={reviewer} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      assetActionLabels={{ loan: '领用' }}
      detail={detail('stock_move', { posting_date: '2026-11-02', quantity: '-2', value: '0.00', source_code: 'CK-1' }, {
        stock_movement: { item_code: 'SKU', item_name: '纸', warehouse: '一号仓', unit: '包' },
        native_asset: { data: { status: 'loaned', location: '三楼', asset_history: [{ occurred_on: '2026-11-03', action: 'loan', actor: 'u1', note: '借出' }] } },
      } as Partial<RecordDetail>)} />);
    expect(screen.getByText('-2 包')).toBeTruthy();
    expect(screen.getByText('本次只变动实物数量，未改变账面金额。')).toBeTruthy();
    expect(screen.getByText('当前状态：领用中 · 位置 三楼')).toBeTruthy();
    expect(screen.getByText('领用')).toBeTruthy();
  });
});

describe('BusinessDetail actions in React', () => {
  const posts: { url: string; body: unknown; headers?: Record<string, string> }[] = [];
  const stub = () => {
    posts.length = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      posts.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) : null, headers: init?.headers as Record<string, string> });
      return new Response(JSON.stringify({ id: 'r-2' }));
    }));
  };

  it('submits a plain action with the reversal date and reports the new record', async () => {
    stub();
    const onSaved = vi.fn();
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      onSaved={onSaved} detail={detail('journal', { status: 'posted' }, { actions: ['request_void', 'edit'] })} />);
    expect(screen.getByRole('button', { name: '修改' }).getAttribute('data-biz')).toBe('action');
    const voidButton = screen.getByRole('button', { name: '申请冲销' });
    expect(voidButton.getAttribute('data-biz')).toBeNull();
    fireEvent.click(voidButton);
    const form = screen.getByRole('form', { name: '申请冲销' });
    fireEvent.change(within(form).getByLabelText('冲销记账日期'), { target: { value: '2026-11-30' } });
    fireEvent.change(within(form).getByLabelText('意见或原因'), { target: { value: '金额录错' } });
    fireEvent.click(within(form).getByLabelText('我已核对原单及本次办理内容'));
    fireEvent.click(within(form).getByRole('button', { name: '申请冲销' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith('r-2'));
    expect(posts[0].url).toBe('/b/record/journal/r-1/actions/request_void');
    expect(posts[0].body).toMatchObject({ version: 3, reason: '金额录错', fields: { posting_date: '2026-11-30' } });
  });

  it('asks for the bank reference when registering a payment', async () => {
    stub();
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{}} statusLabels={{}} actionLabels={{ register: '登记已付款' }}
      detail={detail('payment', { status: 'approved' }, { actions: ['register'] })} />);
    fireEvent.click(screen.getByRole('button', { name: '登记已付款' }));
    const form = screen.getByRole('form', { name: '登记已付款' });
    fireEvent.change(within(form).getByLabelText('银行流水或实际支付凭据编号'), { target: { value: 'BANK-9' } });
    fireEvent.change(within(form).getByLabelText('意见或原因'), { target: { value: '已付款' } });
    fireEvent.click(within(form).getByLabelText('我已核对原单及本次办理内容'));
    fireEvent.click(within(form).getByRole('button', { name: '登记已付款' }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].body).toMatchObject({ fields: { bank_reference: 'BANK-9' } });
  });

  it('uploads an original and asks the host to reopen the record', async () => {
    stub();
    const onReload = vi.fn();
    render(<BusinessDetail base="/b" permissions={operator} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      onReload={onReload} detail={detail('bill', { status: 'posted' })} />);
    fireEvent.click(screen.getByRole('button', { name: '补充原件' }));
    const form = screen.getByRole('form', { name: '补充业务原件' });
    fireEvent.change(within(form).getByLabelText('上传说明'), { target: { value: '补发票' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存原件' }));
    expect(await within(form).findByText('请选择原件。')).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('原件'), { target: { files: [new File(['x'], '发票.pdf')] } });
    fireEvent.click(within(form).getByRole('button', { name: '保存原件' }));
    await waitFor(() => expect(onReload).toHaveBeenCalledWith('r-1'));
    expect(posts[0].url).toBe('/b/record/bill/r-1/originals');
    expect(posts[0].headers).toMatchObject({ 'X-Record-Version': '3', 'X-File-Name': encodeURIComponent('发票.pdf') });
  });

  it('shows the content before a change in the page', () => {
    render(<BusinessDetail base="/b" permissions={reviewer} kindLabels={{}} statusLabels={{}} actionLabels={actionLabels}
      detail={detail('journal', { status: 'posted' }, { history: [
        { data: { subject_version: 1, action: 'edit', reason: '更正', actor: { display_name: '张三' }, subject_kind: 'erp_business_period_source_review', snapshot: { code: 'CJ-1', month: '2026-11', source_code: 'EX-OLD', decision: 'performance_checked', source_snapshot: { documents: [] } } } },
        { data: { subject_version: 2, action: 'edit', reason: '再改', actor: { display_name: '李四' }, subject_kind: 'erp_business_order', subject_id: 'r-1', snapshot: { code: 'PO-OLD' } } },
      ] })} />);
    const buttons = screen.getAllByRole('button', { name: '查看修改前内容' });
    fireEvent.click(buttons[0]);
    expect(within(screen.getByRole('region', { name: '修改前第 1 版' })).getByText('2026-11 · EX-OLD · 履约核对')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '收起修改前内容' }));
    expect(screen.queryByRole('region', { name: '修改前第 1 版' })).toBeNull();
    fireEvent.click(screen.getAllByRole('button', { name: '查看修改前内容' })[1]);
    const region = screen.getByRole('region', { name: '修改前第 2 版' });
    expect(region.querySelector('[data-body="classic"]')).toBeNull();
    expect(within(region).getAllByText(/PO-OLD/).length).toBeGreaterThan(0);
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
