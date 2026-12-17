import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { Table } from './BusinessTable';

/**
 * 业务办理 · 总账与费用 (replaces the manual_journal / profit_close / expense_accrual /
 * expense_settlement branches of web/office_business_forms.js): 手工凭证、损益结转、费用入账、费用付款入账.
 * Same fields, defaults, source reads and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Page<T> { items: T[]; next?: string | null }
interface Master { id: string; code: string; name: string; status?: string }
interface Account { data: { code: string; name: string; purpose?: string } }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
/** An approved reimbursement claim that can be booked. */
export interface ExpenseSource { id: string; version?: number; code: string; title: string; claimant: string; approved?: string; accounting_active?: boolean }
/** A confirmed payment or refund of a claim. */
interface ExpenseSettlement { id: string; version: number; direction: string; reference: string; amount: string; accounting_active?: boolean }
/** The current claim, its approval result, its budget hold and its confirmed money movements. */
export interface ExpenseBasis {
  source: ExpenseSource;
  lines: { key: string; expense_on: string; category: string; merchant: string; description: string }[];
  approved_amounts: { key: string; amount: string; reason?: string }[];
  budget_commitment?: { status: string; month?: string; references?: Data } | null;
  settlements?: ExpenseSettlement[];
}
/** One journal entry line. */
interface Line { id: string; v: Record<string, string> }

export type FinanceKind = 'manual_journal' | 'profit_close' | 'expense_accrual' | 'expense_settlement';

const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
/** Control accounts that only business documents may post to (the server's manual-journal rule). */
const CONTROLLED = ['inventory', 'grni', 'input_tax', 'output_tax', 'payable', 'receivable', 'advance', 'customer_advance', 'fixed_asset', 'depreciation', 'expense_payable', 'payroll_payable',
  'payroll_deductions', 'payroll_other_deductions', 'employee_advance_receivable', 'profit_result'];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
const refValue = (refs: Data | undefined, k: string) => s(refs?.[k]?.id || (typeof refs?.[k] === 'string' ? refs[k] : ''));
const sourceLabel = (x: ExpenseSource) => x.code + ' · ' + x.title + ' · ' + x.claimant + (x.accounting_active ? '（费用已入账）' : '');
const openSettlements = (basis: ExpenseBasis | null) => (basis?.settlements || []).filter((x) => !x.accounting_active);

/** The approved claim with its lines and budget note (classic `expensePreview`). */
export function ExpensePreview({ basis }: { basis: ExpenseBasis | null }) {
  if (!basis) return <p>请选择报销申请，读取当前核准结果后再保存。</p>;
  const approved = new Map(basis.approved_amounts.map((x) => [x.key, x]));
  const reserved = basis.budget_commitment?.status === 'reserved';
  return <>
    <h3>{basis.source.code} · {basis.source.title}</h3>
    <p>报销人 {basis.source.claimant} · 核准合计 {basis.source.approved} 元</p>
    <p>{reserved ? '原申请预算月份 ' + basis.budget_commitment!.month + '；入账沿用原预算归属。' : '原申请预算尚未核对或未恢复，请先在原报销申请办理“核对预算”。'}</p>
    <Table headers={['费用日期', '费用类别', '商家', '说明', '核准金额', '核准意见']} numeric={[4]}
      rows={basis.lines.map((x) => [x.expense_on, x.category, x.merchant, x.description, approved.get(x.key)?.amount || '0.00', approved.get(x.key)?.reason || '按原申请核准'])} />
  </>;
}

export interface FinanceFormProps {
  base?: string;
  kind: FinanceKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The claim a 费用付款入账 starts from. */
  claimId?: string | null;
  masters: Record<RefKey, Master[]>;
  historicalMasters: Record<RefKey, Master[]>;
  accounts: Account[];
  /** The book's default bank account code. */
  defaultBank?: string;
  /** The book's 本年利润 (profit result) account code, if set. */
  profitResult?: string;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function FinanceForm({ base = BUSINESS_CORE, kind, row = null, claimId = null, masters, historicalMasters, accounts, defaultBank = '', profitResult = '',
  kindLabel, onSaved }: FinanceFormProps) {
  const d: Data = row?.data || {};
  const expense = kind === 'expense_accrual' || kind === 'expense_settlement';
  const [loaded, setLoaded] = useState(!expense);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [sources, setSources] = useState<ExpenseSource[]>([]);
  const [basis, setBasis] = useState<ExpenseBasis | null>(null);
  const [note, setNote] = useState('');
  const [lines, setLines] = useState<Line[]>(() => (kind === 'manual_journal' ? (d.entries || [{}, {}]) : []).map((x: Data) => ({ id: x.id || newId(),
    v: { summary: s(x.summary), account: s(x.account), debit: s(x.debit) || '0.00', credit: s(x.credit) || '0.00' } })));
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => {
    const refs: Data | undefined = kind === 'manual_journal' ? d.entries?.[0]?.dimensions : d.references;
    return {
      posting_date: s(d.posting_date) || today(), month: s(d.month) || today().slice(0, 7), reason: '',
      expense_source: s(d.native_claim_id) || s(claimId), expense_query: '', expense_allocation: s(d.native_allocation_id), bank_account: s(d.bank_account) || defaultBank,
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, refValue(refs, k)])),
    };
  });
  const [key] = useState(newId);
  // The claim currently chosen, so a slow read of an earlier choice is ignored.
  const chosen = useRef(v.expense_source);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLineValue = (id: string, name: string, value: string) => setLines((all) => all.map((x) => (x.id === id ? { ...x, v: { ...x.v, [name]: value } } : x)));
  const readBasis = (id: string) => request<ExpenseBasis>(base + '/expense-sources/' + encodeURIComponent(id));
  /** Accruals keep the claim's own budget references while the budget hold is in place. */
  const applyBasis = (found: ExpenseBasis | null) => {
    setBasis(found);
    const held = kind === 'expense_accrual' && found?.budget_commitment?.status === 'reserved' ? found.budget_commitment : null;
    if (held) setV((all) => ({ ...all, ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, s(held.references?.[k]?.id)])) }));
  };

  useEffect(() => {
    if (!expense) return;
    let live = true;
    (async () => {
      const list = (await request<Page<ExpenseSource>>(base + '/expense-sources?limit=100')).items || [];
      if (!live) return;
      const id = chosen.current;
      let found: ExpenseBasis | null = null;
      if (id) {
        found = await readBasis(id);
        if (!live) return;
        if (found && !list.some((x) => x.id === id)) list.unshift(found.source);
      }
      setSources(list);
      applyBasis(found);
      setLoaded(true);
    })().catch((err) => { if (live) setLoadError(formMessage(err, '报销原单暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取报销原单…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const chooseSource = (id: string) => {
    chosen.current = id;
    setV((all) => ({ ...all, expense_source: id, expense_allocation: '' }));
    setBasis(null);
  };
  const loadBasis = () => run(async () => {
    const id = v.expense_source;
    if (!id) throw Error('请选择已核准的报销申请。');
    const found = await readBasis(id);
    if (chosen.current !== id) return;
    applyBasis(found);
  }, '报销原单暂时无法读取，请稍后重试。');
  const findSources = () => run(async () => {
    const result = await request<Page<ExpenseSource>>(base + '/expense-sources?' + new URLSearchParams({ q: v.expense_query, limit: '100' }));
    setSources((list) => { const map = new Map(list.map((x) => [x.id, x])); result.items.forEach((x) => map.set(x.id, x)); return [...map.values()]; });
    setNote('找到 ' + result.items.length + ' 份报销原单。');
  }, '暂时无法查找，请稍后重试。');

  const references = () => Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null]));
  const fields = (): Data => {
    if (kind === 'manual_journal') {
      const refs = references();
      return { posting_date: v.posting_date, entries: lines.map(({ id, v: x }) => ({ id, account: x.account, summary: x.summary, debit: x.debit, credit: x.credit, references: refs })) };
    }
    if (kind === 'profit_close') return { month: v.month };
    if (!basis || basis.source.id !== v.expense_source) throw Error('请先读取当前报销原单与核准结果。');
    if (kind === 'expense_accrual') return { source_id: basis.source.id, source_version: basis.source.version, posting_date: v.posting_date, references: references() };
    const allocation = openSettlements(basis).find((x) => x.id === v.expense_allocation);
    if (!allocation) throw Error('请选择尚未入账的有效资金归属。');
    return { source_id: allocation.id, source_version: allocation.version, posting_date: v.posting_date, bank_account: v.bank_account };
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const path = row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: fields() } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const choose = (label: string, name: string, list: Option[], value: string, onChange: (value: string) => void, required = true, disabled = false, placeholder = '请选择') => (
    <label key={name}>{label}<select name={name} required={required} disabled={disabled} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{placeholder}</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const select = (label: string, name: string, list: Option[], required = true, disabled = false) => choose(label, name, list, v[name] ?? '', (value) => set(name, value), required, disabled);
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const refFields = (historical: boolean, disabled = false) => REFS.map(([k, label]) => select(label, 'ref_' + k,
    ((historical ? historicalMasters : masters)[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name + (historical && x.status !== 'active' ? '（历史资料）' : '') })), false, disabled));
  const banks = accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name }));
  const lineText = (line: Line, label: string, name: string, type: string, attrs: Record<string, string>) => (
    <label key={name}>{label}<input name={name} type={type} required {...attrs} value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)} /></label>
  );

  let body: ReactNode;
  if (kind === 'manual_journal') {
    const journalAccounts = accounts.filter((x) => !CONTROLLED.includes(x.data.purpose || '')).map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name }));
    body = <>
      {text('记账日期', 'posting_date', 'date')}
      <fieldset><legend>业务归属</legend>{refFields(false)}</fieldset>
      <div id="finance-lines">
        {lines.map((line, i) => (
          <fieldset key={line.id} className="business-line" data-line-id={line.id} aria-label={'业务明细 ' + (i + 1)}>
            <legend>业务明细</legend>
            <div className="business-form-grid">
              {lineText(line, '分录摘要', 'summary', 'text', { maxLength: '200' })}
              {choose('会计科目', 'account', journalAccounts, line.v.account, (value) => setLineValue(line.id, 'account', value))}
              {lineText(line, '借方金额（元）', 'debit', 'number', { min: '0', step: '0.01' })}
              {lineText(line, '贷方金额（元）', 'credit', 'number', { min: '0', step: '0.01' })}
            </div>
            <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== line.id))}>移除此明细</button>
          </fieldset>
        ))}
      </div>
      <button type="button" onClick={() => setLines((all) => [...all, { id: newId(), v: { summary: '', account: '', debit: '0.00', credit: '0.00' } }])}>增加明细</button>
    </>;
  } else if (kind === 'profit_close') {
    body = <>
      {text('结转月份', 'month', 'month')}
      <p>权益科目：{profitResult || '尚未设置，请先由管理员创建权益科目并设置业务用途'}</p>
      <p>保存时自动读取原总账，核对收入和费用未结转余额。由另一审批人核准后，在所选月份最后一天结转；无金额月份保留核对记录。来源有变化时重新保存，原结转及历史报告继续保留。</p>
    </>;
  } else {
    const held = kind === 'expense_accrual' && basis?.budget_commitment?.status === 'reserved';
    body = <>
      {choose('已核准的报销申请', 'expense_source', sources.map((x) => ({ id: x.id, label: sourceLabel(x) })), v.expense_source, chooseSource)}
      <button type="button" onClick={loadBasis}>读取当前原单与核准结果</button>
      {text('查找报销原单', 'expense_query', 'text', { maxLength: '160' }, false)}
      <button type="button" onClick={findSources}>按编号或名称查找</button>
      <p className="muted" role="status">{note}</p>
      <section id="finance-expense-preview"><ExpensePreview basis={basis} /></section>
      {text('记账日期', 'posting_date', 'date')}
      {kind === 'expense_accrual' ? <>
        <fieldset><legend>原报销预算归属</legend>{refFields(true, held)}</fieldset>
        <p>沿用原申请预算归属。需要调整时先在原报销申请按流程退回、核对归属并重新审批；入账不会重复预留。</p>
      </> : <>
        {choose('已确认的付款或退款归属', 'expense_allocation', openSettlements(basis).map((x) => ({ id: x.id, label: (x.direction === 'payment' ? '付款' : '退款') + ' · ' + x.reference + ' · ' + x.amount + ' 元' })),
          v.expense_allocation, (value) => set('expense_allocation', value), true, false, basis ? '请选择' : '请先读取原单')}
        {select('对应银行科目', 'bank_account', banks)}
        <p>只按原报销中已确认的实际资金归属入账，不重复生成付款指令。</p>
      </>}
    </>;
  }

  return (
    <form id="finance-document" aria-label={kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {body}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
