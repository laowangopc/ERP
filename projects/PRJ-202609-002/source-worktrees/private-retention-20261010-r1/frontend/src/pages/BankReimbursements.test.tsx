import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BankAction, BankBatch, BankImports, BankMapping, BankPreview, BankRow, BankUpload, type BankRowProps, type FlowFacts } from './Bank';
import { Reimbursement, ReimbursementAction, ReimbursementEdit, ReimbursementReceipt, Reimbursements, type ExpEditView, type ExpLine, type ExpSettleView, type ReimbursementActionProps, type ReimbursementEditProps, type ReimbursementProps } from './Reimbursements';

afterEach(cleanup);
const form = (id: string) => document.querySelector(`form#${id}`) as HTMLFormElement;
const el = <T extends HTMLElement = HTMLInputElement>(f: HTMLFormElement, name: string) => f.elements.namedItem(name) as unknown as T;
const bank = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-bank="${action}"]`);
const exp = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-exp="${action}"]`);
const facts: FlowFacts = { reference: 'R-1', date: '2026-10-01', party: '甲', account: '基本户', amount: '支出 200.00 元', purpose: '采购' };

describe('Bank pages', () => {
  it('lists imports and shows a batch with its archive only when closed', () => {
    render(<BankImports rows={[{ id: 'b1', title: '基本户 · a.csv', meta: '待核对' }]} />);
    expect(bank('batch')?.dataset.id).toBe('b1');
    cleanup();
    const batch = { eyebrow: '', totals: '', original: { href: '/o' }, problems: ['一项'], action: { label: '确认本批核对结案', action: 'close' }, history: [],
      rows: [{ id: 'r1', status: '已说明排除', origin: '本次导入', facts, balance: null, excluded: '手续费' }] };
    render(<BankBatch {...batch} archive={null} />);
    expect(bank('close')).toBeTruthy();
    expect(bank('row')?.dataset.id).toBe('r1');
    expect(screen.getByText('本笔已说明排除，不计入已匹配金额。')).toBeTruthy();
    expect(screen.queryByText('下载本批结案资料包')).toBeNull();
    cleanup();
    render(<BankBatch {...batch} archive="/a" />);
    expect(screen.getByText('下载本批结案资料包').getAttribute('href')).toBe('/a');
  });

  const row: BankRowProps = { facts, balance: { matched: '0.00', remaining: '200.00' }, problem: '', closed: false, actions: [], drafts: [], history: [{ title: '确认匹配', changes: ['本次匹配 1 元'] }],
    matches: [{ id: 'm1', reference: 'C-1', amount: '1', available: null, reason: '', actions: [{ label: '查看已匹配收付款', action: 'open', id: 'c1', cash: true }, { label: '解除这笔匹配', action: 'unmatch', id: 'm1' }] }],
    candidates: { page: { query: '甲', total: 51, range: ' · 本页第 1–50 条', limit: 50, unavailable: 2, paging: [{ label: '下一页', action: 'candidate-page', id: '50' }] },
      items: [{ id: 'c2', facts, available: '200.00', suggested: '200.00', differences: '' }] } };
  it('shows candidates, paging and matches of a row', () => {
    render(<BankRow {...row} />);
    expect(screen.getByRole('status').textContent).toBe('符合查询的有效候选共 51 条 · 本页第 1–50 条 · 每页最多 50 条。');
    expect(el(form('bank-candidate-search'), 'query').value).toBe('甲');
    expect(el(form('bank-candidate-search'), 'query').required).toBe(false);
    expect(bank('candidate-page')?.dataset.id).toBe('50');
    expect(bank('match')?.dataset.id).toBe('c2');
    expect(bank('unmatch')?.dataset.id).toBe('m1');
    expect(document.querySelector<HTMLElement>('[data-cash="open"]')?.dataset.id).toBe('c1');
    cleanup();
    render(<BankRow {...row} candidates={null} closed />);
    expect(form('bank-candidate-search')).toBeNull();
  });

  it('keeps the import forms and offers no import while errors remain', () => {
    render(<BankUpload accounts={{ options: [], chosen: '', alias: '' }} testCheck />);
    expect(['account', 'file', 'encoding', 'synthetic'].every(n => el(form('bank-upload'), n))).toBe(true);
    cleanup();
    render(<BankMapping sample={['a / b']} headers={['日期', '金额']} columns={[{ label: '发生日期', name: 'occurred_on', value: '日期', required: true }, { label: '币种', name: 'currency', value: '', required: false }]} />);
    expect([...new FormData(form('bank-mapping'))]).toEqual([['occurred_on', '日期'], ['currency', '']]);
    expect(el<HTMLSelectElement>(form('bank-mapping'), 'occurred_on').required).toBe(true);
    cleanup();
    render(<BankPreview rows={[{ number: 1, facts }]} errors={['第 2 行']} />);
    expect(form('bank-import')).toBeNull();
    expect(bank('mapping')).toBeTruthy();
    cleanup();
    render(<BankPreview rows={[{ number: 1, facts }]} errors={[]} />);
    expect(el(form('bank-import'), 'confirmed').required).toBe(true);
  });

  it('carries the fields of matching and of creating an entry', () => {
    const base = { submit: '确认', current: { facts, balance: null }, notes: [], after: '', areas: [], fields: [], chosen: null, entry: null };
    render(<BankAction {...base} action="match" chosen={facts} fields={[{ label: '本次匹配金额（元）', name: 'amount', value: '200.00', type: 'number', max: '200.00' }]} areas={[{ label: '差异核对依据', name: 'difference_reason', required: true }]} />);
    expect(form('bank-action').dataset.action).toBe('match');
    expect(el(form('bank-action'), 'amount').max).toBe('200.00');
    expect(el<HTMLTextAreaElement>(form('bank-action'), 'difference_reason').required).toBe(true);
    cleanup();
    render(<BankAction {...base} action="create-entry" entry={{ directions: [['payment', '付款']], parents: [['p1', '原收款']], purpose: '采购' }} />);
    const fd = new FormData(form('bank-action'));
    expect([fd.get('direction'), fd.get('parent_id'), fd.get('purpose')]).toEqual(['payment', '', '采购']);
  });
});

describe('Reimbursement pages', () => {
  it('lists claims and shows a claim', () => {
    render(<Reimbursements filters={[['pending', '未办完'], ['all', '全部']]} filter="all" query="甲" rows={[{ id: 'x1', title: '甲', meta: '', money: '' }]} />);
    expect((document.getElementById('exp-filter') as HTMLSelectElement).value).toBe('all');
    expect((document.getElementById('exp-query') as HTMLInputElement).value).toBe('甲');
    expect(exp('open')?.dataset.id).toBe('x1');
    cleanup();
    const review = { rows: [['核对人', '乙']] as [string, string][], decisions: [{ title: 'B', reason: '理由' }] };
    const claim: ReimbursementProps = { status: '待结清', code: 'C', claimant: '甲', purpose: '', dates: '', rows: [], problems: [], workflow: true, actions: [{ label: '确认报销办结', action: 'close' }], archive: '/a',
      lines: [{ title: '费用 1', meta: '', description: '', source: '', invoice: '发票', relation: '', receipt: 'v1', requested: '80.00 元', approved: '尚未核准', reason: '' }],
      duplicates: { status: '有费用来源需要本人核对', warnings: [], current: review, approved: null, blocked: true, candidates: [{ title: 'B', money: '', reference: 'T', shared: true, id: 'x2' }] },
      originals: [], settlements: [{ text: '付款', meta: '', exception: '', release: '', actions: [{ label: '解除本项付款归属', action: 'release', id: 's1' }] }], approvals: [], history: [{ text: '办理', review, before: '修改前' }] };
    render(<Reimbursement {...claim} />);
    const actions = document.querySelector('.actions') as HTMLElement;
    expect([...actions.children].map(c => c.textContent)).toEqual(['返回财务流程', '确认报销办结', '下载报销结案包']);
    expect(exp('receipt')?.dataset.id).toBe('v1');
    expect(exp('release')?.dataset.id).toBe('s1');
    expect(screen.getByText(/原始依据内容相同/)).toBeTruthy();
    expect(screen.getByText(/请先退回修改/)).toBeTruthy();
  });

  const line = (key: string, receipt = ''): ExpLine => ({ key, expense_on: '2026-10-01', category: '差旅', merchant: '商家', amount: '80.00', source_reference: '', source_amount: '', description: '说明', receipt_id: receipt, exception_reason: '', merchant_exception: '' });
  it('binds the employee name and applies what the host pushes without losing input', () => {
    let view!: ExpEditView;
    const release = vi.fn(), attach = (v: ExpEditView) => { view = v; return release; };
    const p: ReimbursementEditProps = { isNew: true, heads: [], dates: [], purpose: '', kind: 'self', employee: '', claimant: '本人甲', employees: [{ id: 'e1', name: '员工乙', label: '员工乙 · 01' }],
      receipts: [['v1', '发票一'], ['v2', '发票二']], notice: '说明', lines: [line('l1', 'v2')], day: '', items: [], testCheck: false, submit: '保存报销草稿', attach };
    const { unmount } = render(<ReimbursementEdit {...p} />);
    const f = form('exp-edit'), name = el(f, 'claimant'), staff = el<HTMLSelectElement>(f, 'employee_id');
    expect(f.dataset.new).toBe('true');
    expect(staff.disabled).toBe(true);
    fireEvent.change(el(f, 'claimant_kind'), { target: { value: 'employee' } });
    expect([staff.disabled, staff.required, name.readOnly, name.value]).toEqual([false, true, true, '']);
    fireEvent.change(staff, { target: { value: 'e1' } });
    expect(name.value).toBe('员工乙');

    const lines = () => [...document.querySelectorAll<HTMLElement>('[data-line]')];
    const amount = () => lines()[0].querySelector('[name=amount]') as HTMLInputElement;
    fireEvent.change(amount(), { target: { value: '66.00' } });
    act(() => view.addLine(line('l2')));
    act(() => view.receipts([['v3', '发票三'], ['v2', '发票二']], '已更新'));
    expect(lines().map(l => l.dataset.line)).toEqual(['l1', 'l2']);
    expect(amount().value).toBe('66.00');
    expect((lines()[0].querySelector('[name=receipt_id]') as HTMLSelectElement).value).toBe('v2');
    expect(document.getElementById('exp-receipt-notice')?.textContent).toBe('已更新');
    act(() => view.removeLine('l1'));
    expect(lines().map(l => l.dataset.line)).toEqual(['l2']);
    expect(screen.getByText('费用 1')).toBeTruthy();
    unmount();
    expect(release).toHaveBeenCalled();
  });

  const action = (more: Partial<ReimbursementActionProps>): ReimbursementActionProps => ({ action: 'settle', submit: '确认', notes: [], allocation: '', duplicates: [], decisions: [], settle: null, day: '2026-10-01', items: [{ id: 'o1', filename: '回单' }], attach: () => () => {}, ...more });
  it('limits the settled amount to the chosen entry, also after a new search', () => {
    let view!: ExpSettleView;
    render(<ReimbursementAction {...action({ attach: v => { view = v; return () => {}; }, settle: [{ label: 'A', info: '甲', max: '80', exception: false }, { label: 'B', info: '乙', max: '50', exception: true }] })} />);
    const f = form('exp-action'), amount = el(f, 'amount'), relation = el<HTMLTextAreaElement>(f, 'party_exception');
    expect([amount.value, amount.max, relation.required]).toEqual(['80', '80', false]);
    fireEvent.change(el(f, 'candidate'), { target: { value: '1' } });
    expect([amount.value, amount.max, relation.required]).toEqual(['50', '50', true]);
    act(() => view.candidates([]));
    expect(new FormData(f).get('candidate')).toBe('');
    expect(amount.value).toBe('');
    expect(document.getElementById('exp-candidate-info')?.textContent).toContain('请先登记并确认实际收付款');
    act(() => view.candidates([{ label: 'C', info: '丙', max: '30', exception: false }]));
    expect([new FormData(f).get('candidate'), amount.value]).toEqual(['0', '30']);
  });

  it('never preselects a duplicate conclusion and keeps approval decisions per line', () => {
    render(<ReimbursementAction {...action({ action: 'review-duplicates', duplicates: [{ legend: 'B', money: '', reference: '', conclusion: ['same_source_split', '同一笔费用'] }] })} />);
    const field = document.querySelector('[data-duplicate="0"]') as HTMLElement;
    expect((field.querySelector('[name=conclusion]') as HTMLSelectElement).value).toBe('');
    expect((field.querySelector('[name=reason]') as HTMLTextAreaElement).minLength).toBe(10);
    cleanup();
    render(<ReimbursementAction {...action({ action: 'approve', decisions: [{ key: 'l1', legend: '费用', amount: '80.00' }] })} />);
    const amount = document.querySelector('[data-decision="l1"] [name=approved_amount]') as HTMLInputElement;
    expect([amount.value, amount.max, amount.min]).toEqual(['80.00', '80.00', '0']);
    cleanup();
    render(<ReimbursementAction {...action({ action: 'release', allocation: 's1' })} />);
    expect(new FormData(form('exp-action')).get('allocation_id')).toBe('s1');
  });

  it('links the source invoice only when the finance workspace runs', () => {
    render(<ReimbursementReceipt rows={[]} href={null} />);
    expect(document.querySelector('a')).toBeNull();
  });
});
