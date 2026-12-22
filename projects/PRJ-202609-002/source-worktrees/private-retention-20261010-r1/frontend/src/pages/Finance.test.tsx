import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CashAction, Cashbook, CashCorrect, CashDetail, CashNew, CashPurchase, CashUpload } from './Cashbook';
import { AccountPicker, FinanceAccountForm, FinanceAccounts } from './FinanceAccounts';
import { ObligationAction, ObligationDetail, ObligationEdit, Obligations, type ObligationEditProps } from './Obligations';

afterEach(cleanup);
const form = (id: string) => document.querySelector(`form#${id}`) as HTMLFormElement;
const el = <T extends HTMLElement = HTMLInputElement>(f: HTMLFormElement, name: string) => f.elements.namedItem(name) as unknown as T;
const cash = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-cash="${action}"]`);
const accounts = { options: [{ id: 'a1', key: 'KEY', version: 3, label: '基本户' }], chosen: '', alias: '旧别名' };

describe('Finance accounts', () => {
  it('lists accounts and keeps the form contract', () => {
    render(<FinanceAccounts rows={[{ id: 'a1', title: '基本户', meta: '正在使用' }]} />);
    expect(document.querySelector('[data-finance-account="open"][data-id="a1"]')).toBeTruthy();
    cleanup();
    render(<FinanceAccountForm action="rename" id="a1" version="2" fields={[{ label: '账户名称', name: 'name', value: '旧' }]} hint="" testCheck={false} submit="更改名称" />);
    expect({ ...form('finance-account-form').dataset }).toEqual({ action: 'rename', id: 'a1', version: '2' });
    expect(el(form('finance-account-form'), 'confirmed').required).toBe(true);
  });

  it('uses either a registered account or the alias', () => {
    render(<form id="t"><AccountPicker {...accounts} /></form>);
    const f = form('t'), select = el<HTMLSelectElement>(f, 'account_choice');
    expect(el(f, 'account').required).toBe(true);
    fireEvent.change(select, { target: { value: 'a1' } });
    expect(select.selectedOptions[0].dataset).toMatchObject({ matchKey: 'KEY', version: '3' });
    expect(el(f, 'account').disabled).toBe(true);
    expect(el(f, 'account').closest('label')?.hidden).toBe(true);
  });
});

describe('Cashbook pages', () => {
  it('shows the list and a record', () => {
    render(<Cashbook rows={[{ id: 'e1', title: '甲 · 付款 1 元', meta: '待核对' }]} />);
    expect(cash('open')?.dataset.id).toBe('e1');
    cleanup();
    render(<CashDetail eyebrow="待核对" title="甲" purpose="采购" rows={[]} actions={[{ label: '确认资金事实', action: 'confirm' }]} originals={[{ error: '缺失' }]} history={['办理']}
      allocations={[{ text: '分配', note: '', exception: '', actions: [{ label: '解除这笔分配', action: 'release', id: 'x1' }] }]} corrections={[{ meta: '更正', rows: [['更正前', 'a']] }]} />);
    expect(cash('release')?.dataset.id).toBe('x1');
    expect(screen.getByText('查看更正前后事实（1 次）')).toBeTruthy();
  });

  it('asks for the original entry only for a refund', () => {
    render(<CashNew accounts={accounts} directions={[['payment', '付款'], ['refund_in', '收到退款']]} fields={[{ label: '金额', name: 'amount', value: '' }]} parents={{ refund_in: [['e1', '原付款']], refund_out: [] }} testCheck />);
    const f = form('cash-new'), parent = el<HTMLSelectElement>(f, 'parent_id');
    expect([parent.disabled, new FormData(f).has('parent_id')]).toEqual([true, false]);
    fireEvent.change(el<HTMLSelectElement>(f, 'direction'), { target: { value: 'refund_in' } });
    const refund = el<HTMLSelectElement>(f, 'parent_id');
    expect([refund.disabled, refund.required, refund.options.length]).toEqual([false, true, 2]);
  });

  it('corrects with old facts filled in', () => {
    render(<CashCorrect accounts={accounts} directions={[['payment', '付款'], ['receipt', '收款']]} direction="receipt" parents={[['e1', '原']]} parent="e1" fields={[]} purpose="用途" day="2026-01-01" items={[{ id: 'o1', filename: 'a.txt' }]} />);
    const data = new FormData(form('cash-correct'));
    expect([data.get('direction'), data.get('parent_id'), data.get('purpose'), data.get('occurred_on')]).toEqual(['receipt', 'e1', '用途', '2026-01-01']);
  });

  it('carries the action, the allocation and the reconciliation notes', () => {
    render(<CashAction action="release" submit="保存" day="2026-01-01" items={[{ id: 'o1', filename: 'a.txt' }]} allocation="x1" purchases={null} notes={[{ text: '说明' }]} fields={[]} areas={[]} />);
    expect(new FormData(form('cash-action')).get('allocation_id')).toBe('x1');
    cleanup();
    render(<CashPurchase eyebrow="财务待核对" title="净验收" lead="差额" rows={[]} problems={['缺发票']} notes={['例外']} actions={[{ label: '重开', action: 'reopen' }]} allocations={[]} previous={['上次']} />);
    expect(cash('reopen')).toBeTruthy();
    cleanup();
    render(<CashUpload />);
    expect(el(form('cash-upload'), 'original').type).toBe('file');
  });
});

const facts: ObligationEditProps['facts'] = { direction: 'payable', party: '供应商', basisKind: 'manual', basisId: '', basisReference: '', partyException: '', purpose: '', employee: '', category: '', terms: [{ key: 'first', title: '一次结算', due: '2026-01-01', amount: '' }] };
const edit: ObligationEditProps = {
  returns: { settlement: null, subscription: null }, isNew: true, day: '2026-01-01', testCheck: false, directions: [['receivable', '应收'], ['payable', '应付']],
  kinds: [['manual', '本地原件'], ['contract', '已有合同']], categories: [['salary', '工资'], ['loan', '员工借款归还']], employees: [{ id: 'p1', name: '测试甲', label: '测试甲 · P1' }],
  before: [], after: [], facts, findSources: async () => ({ items: [], notice: '' }), warn: () => {},
};

describe('Obligation pages', () => {
  it('lists with the current filters', () => {
    render(<Obligations directions={[['payable', '应付']]} direction="payable" states={[['active', '待结清']]} filter="active" query="甲" rows={[]} />);
    expect((document.querySelector('#obli-filter-state') as HTMLSelectElement).value).toBe('active');
    expect((document.querySelector('#obli-query') as HTMLInputElement).value).toBe('甲');
    expect(screen.getByText('当前没有这类往来')).toBeTruthy();
  });

  it('shows the ways back beside the record', () => {
    render(<ObligationDetail returns={{ settlement: 'p1', subscription: 'r1' }} legalReturn workflowReturn eyebrow="应付" party="甲" lead="" rows={[]} problems={[]} actions={[]} terms={[{ title: '第一期', due: '今天', rows: [['应结', '1 元']] }]}
      basis={{ text: '原件', source: '查看来源合同', exception: '' }} originals={[]} settlements={[]} noncash={[]} followups={[]} history={[]} />);
    for (const s of ['[data-settlement-return="p1"]', '[data-sub-bill="return"][data-owner-id="r1"]', '[data-obli-legal-return]', '[data-wf="return-finance"]', '[data-obli="source"]']) expect(document.querySelector(s)).toBeTruthy();
  });

  it('adds and removes terms, dropping the old command key', () => {
    const warn = vi.fn(), input = vi.fn();
    render(<ObligationEdit {...edit} warn={warn} />);
    form('obli-edit').addEventListener('input', input);
    fireEvent.click(screen.getByText('移除此期'));
    expect(warn).toHaveBeenCalledWith('至少保留一期结算计划。');
    fireEvent.click(screen.getByText('增加一期'));
    const terms = [...document.querySelectorAll<HTMLElement>('[data-term]')];
    expect(terms.length).toBe(2);
    expect(terms[1].dataset.term).toMatch(/^t_[0-9a-f]{32}$/);
    fireEvent.click(screen.getAllByText('移除此期')[0]);
    expect([...document.querySelectorAll<HTMLElement>('[data-term]')].map(x => x.dataset.term)).toEqual([terms[1].dataset.term]);
    expect(input).toHaveBeenCalledTimes(2);
  });

  it('fixes direction, party and basis for an employee settlement', () => {
    render(<ObligationEdit {...edit} />);
    const f = form('obli-edit'), get = (n: string) => el<HTMLSelectElement>(f, n);
    expect(get('employee_category').disabled).toBe(true);
    fireEvent.change(get('employee_id'), { target: { value: 'p1' } });
    fireEvent.change(get('employee_category'), { target: { value: 'loan' } });
    expect([get('direction').value, get('party').value, get('basis_kind').value]).toEqual(['receivable', '测试甲', 'manual']);
    expect([get('direction').disabled, get('party').disabled, get('basis_kind').disabled, get('employee_category').required]).toEqual([true, true, true, true]);
    fireEvent.change(get('employee_id'), { target: { value: '' } });
    expect([get('direction').disabled, get('employee_category').value]).toEqual([false, '']);
  });

  it('reads sources when the basis is a contract', async () => {
    const findSources = vi.fn(async () => ({ items: [{ id: 'c1', label: '合同', info: '来源对方：甲' }], notice: '请选择' }));
    render(<ObligationEdit {...edit} findSources={findSources} />);
    const f = form('obli-edit');
    await act(async () => { fireEvent.change(el<HTMLSelectElement>(f, 'basis_kind'), { target: { value: 'contract' } }); });
    expect(findSources).toHaveBeenCalledWith('contract', '');
    expect(document.querySelector('#obli-source-info')?.textContent).toBe('请选择');
    fireEvent.change(el<HTMLSelectElement>(f, 'basis_id'), { target: { value: 'c1' } });
    expect(document.querySelector('#obli-source-info')?.textContent).toBe('来源对方：甲');
    expect(el(f, 'basis_reference').disabled).toBe(true);
  });

  it('proposes the settled amount from cash and term, and searches again', async () => {
    const candidate = { label: '流水', info: '甲', available: '100', refund: false, exception: false };
    const find = vi.fn(async () => [{ ...candidate, available: '500', refund: true, exception: true }]);
    render(<ObligationAction returns={edit.returns} action="settle" submit="登记本次结算" day="2026-01-01" items={[]} allocation="" notes={[]} terms={null} parts={[]}
      settle={{ candidates: [candidate], terms: [{ key: 'a', label: '一', remaining: '60' }, { key: 'b', label: '二', remaining: '200' }], find }} />);
    const f = form('obli-action');
    expect([el(f, 'amount').value, el(f, 'amount').max]).toEqual(['60', '60']);
    fireEvent.change(el<HTMLSelectElement>(f, 'term_key'), { target: { value: 'b' } });
    expect(el(f, 'amount').value).toBe('100');
    await act(async () => { fireEvent.click(screen.getByText('查找可结算资金')); });
    expect([el(f, 'amount').value, el<HTMLTextAreaElement>(f, 'party_exception').required]).toEqual(['500', true]);
  });
});
