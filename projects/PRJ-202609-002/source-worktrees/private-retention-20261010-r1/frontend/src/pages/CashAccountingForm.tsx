import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';
import { Table } from './BusinessTable';

/**
 * 业务办理 · 原资金分类入账 / 原资金关联已有入账 (replaces web/office_cash_forms.js).
 * Same steps, fields, wording and command as the classic dialog: choose a confirmed cash source, read it with
 * its available amount, then classify it into lines (journal) or link it to an already posted document (link).
 */
interface Page<T> { items: T[]; next?: string | null }
interface CashChoice { id: string; reference: string; direction: string; party: string; amount: string; company_assigned?: boolean }
interface Slot { id: string; summary?: string; account?: string; amount?: string; parent_line_id?: string; counter_debit?: boolean; references?: Record<string, { name?: string } | null> }
/** GET /cash-sources/{id}. */
interface CashSource {
  source: { id: string; version: number; reference: string; direction: string; party: string; amount: string; parent_id?: string | null };
  available: string;
  allocations: { id: string; purchase_code: string; unlinked: string }[];
}
interface Master { id: string; code: string; name: string }
interface Account { data: { code: string; name: string; purpose?: string } }
/** Seed from an approved employee advance request (or GET …/funding-options). */
export interface EmployeeAdvanceSeed { code: string; available: string; request_id: string; approved_version: number }
/** Seed from a funded employee advance being returned. */
export interface EmployeeAdvanceReturnSeed { code: string; available: string; funding_id: string; loan_basis: string; request_id: string }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Option = { id: string; label: string };
type Line = { id: string; account: string; parent_line_id: string; amount: string; summary: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';

export type CashAccountingKind = 'native_cash_journal' | 'native_cash_link';

export const CASH_DIRECTIONS: Record<string, string> = { payment: '付款', receipt: '收款', refund_in: '原付款收回', refund_out: '退回原收款' };
const CONTROLS = ['bank', 'inventory', 'grni', 'payable', 'receivable', 'advance', 'customer_advance', 'fixed_asset', 'depreciation', 'expense_payable', 'payroll_payable',
  'payroll_deductions', 'payroll_other_deductions', 'employee_advance_receivable', 'profit_result', 'input_tax', 'output_tax', 'purchase_variance', 'cost_of_sales',
  'payroll_expense', 'payroll_social_expense', 'opening_equity'];
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
const TARGET_KINDS: Option[] = Object.entries({ payment: '采购付款与退款', purchase_advance: '采购预付与退回', sale_collection: '客户收款与退款', sale_advance: '客户预收与退款',
  payroll_settlement: '薪资付款与收回', asset_disposal: '资产处置回收款', manual_journal: '普通记账凭证' }).map(([id, label]) => ({ id, label }));
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const blankLine = (): Line => ({ id: newId(), account: '', parent_line_id: '', amount: '', summary: '' });
const toLines = (slots: Slot[]): Line[] => (slots.length ? slots.map((x) => ({ id: x.id || newId(), account: x.account || '', parent_line_id: x.parent_line_id || '',
  amount: x.amount || '', summary: x.summary || '' })) : [blankLine()]);

/** The cash body section of a document's detail (classic OfficeCashForms.documentBody). */
export function CashBody({ record: row, admin = false, onOpenAdvanceRequest }: { record: BusinessRecord; admin?: boolean; onOpenAdvanceRequest?: (id: string) => void }) {
  const d = row.data as Data;
  const k = row.kind.replace('erp_business_', '');
  const hidden = d.private_originals_policy === 'payroll_admin' && !admin;
  return (
    <div data-body="cash">
      {Boolean(d.employee_advance_request_id) && (
        <p>{'员工资金发放 · 原申请 ' + (d.employee_advance_request_code ?? '')}{' '}
          <button type="button" onClick={() => onOpenAdvanceRequest?.(String(d.employee_advance_request_id))}>查看原申请与借款记录</button></p>)}
      <p>{(CASH_DIRECTIONS[d.direction] ?? '') + ' · 原对方 ' + (d.native_party ?? '') + ' · 原资金日期 ' + (d.native_occurred_on ?? '')}</p>
      <p>{k === 'native_cash_link' ? '关联已有入账，本单不再生成分录。原凭证日期 ' + (d.linked_posting_date ?? '') : '按核准分类沿原资金记账。'}</p>
      <p>{d.party_relation}</p>
      <p>{d.coverage === 'purchase_allocation' ? '使用原采购已分配金额，不再占用一次资金。' : '使用原资金尚未分配金额。'}</p>
      <Table headers={['分类明细', '科目', '金额（元）', '方向', '原归属']} numeric={[2]}
        rows={((d.cash_slots || []) as Slot[]).map((x) => [x.summary ?? '—', x.account ?? '—', money(x.amount), x.counter_debit ? '借方' : '贷方',
          Object.values(x.references || {}).filter(Boolean).map((r) => r!.name).join(' · ')])} />
      <h3>沿用的资金依据</h3>
      {hidden ? <p>薪资资金原件请由有权限的管理员核对。</p> : (
        <ul>
          {((d.native_originals || []) as Data[]).map((x) => (
            <li key={x.id}><a href={BUSINESS_CORE + '/cash-originals/' + encodeURIComponent(row.id) + '/' + encodeURIComponent(x.id)}>{x.filename}</a> · {x.reason}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export interface CashAccountingFormProps {
  base?: string;
  kind: CashAccountingKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** A cash source the form was started from. */
  sourceId?: string | null;
  employeeAdvance?: EmployeeAdvanceSeed | null;
  employeeAdvanceReturn?: EmployeeAdvanceReturnSeed | null;
  accounts: Account[];
  masters: Record<RefKey, Master[]>;
  /** Labels of business kinds, for refund parents. */
  kindLabels?: Record<string, string>;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function CashAccountingForm({ base = BUSINESS_CORE, kind, row = null, sourceId = null, employeeAdvance = null, employeeAdvanceReturn = null,
  accounts, masters, kindLabels = {}, kindLabel, onSaved }: CashAccountingFormProps) {
  const journal = kind === 'native_cash_journal';
  const d: Data = row?.data || {};
  const startId: string = d.native_cash_id || sourceId || '';
  const returning = employeeAdvanceReturn;
  const [advance, setAdvance] = useState<EmployeeAdvanceSeed | null>(employeeAdvance);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [sources, setSources] = useState<Option[]>([]);
  const [source, setSource] = useState<CashSource | null>(null);
  const [parents, setParents] = useState<BusinessRecord[]>([]);
  const [allocations, setAllocations] = useState<Option[]>([]);
  const [targets, setTargets] = useState<Option[]>(d.target_document_id ? [{ id: d.target_document_id, label: d.target_code }] : []);
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => ({
    source_query: '', source_id: startId, posting_date: d.posting_date || today(), bank_account: d.bank_account || '', refund_of: '',
    target_kind: d.target_kind || 'payment', target_query: '', target_document_id: d.target_document_id || '', native_purchase_allocation_id: '',
    party_relation: d.party_relation || '', reason: d.reason || '',
    ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, d.references?.[k]?.id || ''])),
  }));
  const [notes, setNotes] = useState({ source: '请读取原资金后核对金额、对方和已有分配。', target: '不选择原采购分配时，使用原资金未分配金额。已有采购分配只关联对应凭证，不再占用一次资金。' });
  // A new command key after every change, so a retry without changes reuses the same key.
  const [key, setKey] = useState(newId);
  const ticket = useRef(0);
  const touched = () => { if (!busy) setKey(newId()); };
  const set = (name: string, value: string) => { setV((all) => ({ ...all, [name]: value })); touched(); };
  const setLine = (id: string, patch: Partial<Line>) => { setLines((all) => all.map((x) => (x.id === id ? { ...x, ...patch } : x))); touched(); };
  const fixed = Boolean(advance || returning);
  const refund = Boolean(source?.source.parent_id);
  const parent = parents.find((x) => x.id === v.refund_of) || null;

  const readSource = async (id: string) => {
    if (!id) throw Error('请先选择一笔已确认的原资金。');
    const t = ++ticket.current;
    setSource(null); setNotes((n) => ({ ...n, source: '正在读取原资金与已有关联…' }));
    const result = await request<CashSource>(base + '/cash-sources/' + encodeURIComponent(id));
    if (t !== ticket.current) return;
    const f = result.source;
    setSource(result);
    setNotes((n) => ({ ...n, source: f.reference + ' · ' + CASH_DIRECTIONS[f.direction] + ' · ' + f.party + ' · 原金额 ' + f.amount + ' 元 · 未分配可用 ' + result.available + ' 元。' }));
    if (!journal) {
      const list = result.allocations.map((x) => ({ id: x.id, label: x.purchase_code + ' · 尚未关联 ' + x.unlinked + ' 元' }));
      setAllocations(list);
      setV((all) => ({ ...all, native_purchase_allocation_id: list.some((x) => x.id === d.native_purchase_allocation_id) ? d.native_purchase_allocation_id : '' }));
    }
    let found: BusinessRecord[] = [];
    if (f.parent_id) {
      const result = await request<Page<BusinessRecord>>(base + '/cash-parents/' + encodeURIComponent(f.parent_id));
      if (t !== ticket.current) return;
      found = result.items;
    }
    setParents(found);
    setV((all) => ({ ...all, refund_of: found.some((x) => x.id === d.refund_of) ? d.refund_of : '' }));
    if (journal) setLines(toLines(d.native_cash_id === id ? (d.cash_slots || []) : []));
    setKey(newId());
  };

  useEffect(() => {
    let live = true;
    (async () => {
      let seed = employeeAdvance;
      if (d.employee_advance_request_id) {
        seed = await request<EmployeeAdvanceSeed>('/api/erp/office/employee-advances/' + encodeURIComponent(d.employee_advance_request_id) + '/funding-options');
        if (!live) return;
        setAdvance(seed);
      }
      const choices = await request<Page<CashChoice>>(base + '/cash-sources?limit=100');
      if (!live) return;
      const list = choices.items.filter((x) => (returning ? x.company_assigned && ['receipt', 'refund_in'].includes(x.direction) : !seed || (x.company_assigned && x.direction === 'payment')))
        .map((x) => ({ id: x.id, label: x.reference + ' · ' + CASH_DIRECTIONS[x.direction] + ' · ' + x.party + ' · ' + x.amount + ' 元' }));
      if (startId && !list.some((x) => x.id === startId)) list.push({ id: startId, label: d.native_cash_reference || '已选原资金，读取后核对' });
      setSources(list);
      if (journal) setLines([blankLine()]);
      setLoaded(true);
      if (startId) await readSource(startId).catch((err) => { if (live) setError(formMessage(err, '原资金暂时无法读取，请稍后重试。')); });
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可选原资金暂时无法读取，请刷新重试。')); });
    return () => { live = false; ticket.current++; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选原资金…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).then(() => setKey(newId())).catch((err) => setError(formMessage(err, fallback)));
  };

  const changeSource = (id: string) => {
    set('source_id', id);
    ticket.current++; setSource(null);
    setNotes((n) => ({ ...n, source: '来源已更换，请重新读取。' }));
  };
  const changeRefund = (id: string) => {
    set('refund_of', id);
    if (journal) setLines([blankLine()]);
  };
  const changeTargetKind = (id: string) => {
    setV((all) => ({ ...all, target_kind: id, target_document_id: '' })); touched();
    setTargets([]);
  };

  const findSource = () => run(async () => {
    const t = ++ticket.current;
    setSource(null);
    const result = await request<Page<CashChoice>>(base + '/cash-sources?' + new URLSearchParams({ q: v.source_query, limit: '100' }));
    if (t !== ticket.current) return;
    const found = result.items.filter((x) => (returning ? x.company_assigned && ['receipt', 'refund_in'].includes(x.direction) : !advance || (x.company_assigned && x.direction === 'payment')));
    setSources(found.map((x) => ({ id: x.id, label: x.reference + ' · ' + x.party + ' · ' + CASH_DIRECTIONS[x.direction] + ' · ' + x.amount + ' 元' })));
    setV((all) => ({ ...all, source_id: '' }));
    setNotes((n) => ({ ...n, source: '找到 ' + found.length + ' 笔可选原资金。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') + '选择后读取原资金。' }));
  }, '暂时无法查找，请稍后重试。');

  const findTarget = () => run(async () => {
    const targetKind = v.target_kind;
    if (!targetKind) throw Error('请选择已有入账类型。');
    const result = await request<Page<BusinessRecord>>(base + '/documents/' + targetKind + '?' + new URLSearchParams({ q: v.target_query, status: 'posted', limit: '100' }));
    setTargets(result.items.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.posting_date + ' · ' + (x.data.bank_reference || x.data.title || '已入账原单') })));
    setV((all) => (all.target_kind === targetKind ? { ...all, target_document_id: '' } : all));
    setNotes((n) => ({ ...n, target: '找到 ' + result.items.length + ' 项，保存时核对银行方向、完整金额和原单关系。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') }));
  }, '暂时无法查找，请稍后重试。');

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      if (!source || source.source.id !== v.source_id) throw Error('请先读取当前选择的原资金。');
      const f = source.source;
      const fields: Data = { source_id: f.id, source_version: f.version, posting_date: v.posting_date, bank_account: v.bank_account, refund_of: v.refund_of || null,
        party_relation: v.party_relation };
      if (advance) Object.assign(fields, { employee_advance_request_id: advance.request_id, employee_advance_approved_version: advance.approved_version });
      if (returning) Object.assign(fields, { employee_advance_return_of: returning.funding_id, employee_advance_loan_basis: returning.loan_basis,
        employee_advance_return_request_id: returning.request_id });
      if (journal) {
        fields.references = f.parent_id ? {} : Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null]));
        fields.lines = lines.map((x) => ({ id: x.id, amount: x.amount, summary: x.summary, ...(f.parent_id ? { parent_line_id: x.parent_line_id } : { account: x.account }) }));
      } else Object.assign(fields, { target_document_id: v.target_document_id, native_purchase_allocation_id: v.native_purchase_allocation_id || null });
      const path = row ? `/record/${kind}/${encodeURIComponent(row.id)}/actions/edit` : `/create/${kind}`;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], opts: { required?: boolean; hidden?: boolean; onChange?: (value: string) => void } = {}) => (
    <label key={name} hidden={opts.hidden}>{label}<select name={name} required={!opts.hidden && (opts.required ?? true)} value={v[name] ?? ''}
      onChange={(e) => (opts.onChange ?? ((x: string) => set(name, x)))(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const lineAccounts = accounts.filter((x) => (fixed ? x.data.purpose === 'employee_advance_receivable' : !CONTROLS.includes(x.data.purpose || '')))
    .map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name }));
  const parentSlots = ((parent?.data.cash_slots || []) as Slot[]).map((x) => ({ id: x.id, label: x.summary + ' · ' + x.account + ' · 原金额 ' + x.amount + ' 元' }));

  return (
    <>
      <p>{journal ? '沿已确认原资金逐项分类记账；报销、采购、薪资及公司往来请先从相应业务办理。' : '选择已经入账的原单或凭证。本次只保存资金对应关系，保留原记账日期。'}</p>
      <form id="cash-accounting-form" aria-label={kindLabel} onSubmit={submit}>
        {returning && <p>{'借款归还 ' + returning.code + ' · 当前可归还 ' + returning.available + ' 元。请选择实际收回的人民币资金，原发放申请、员工应收和历史会计凭证将保留。'}</p>}
        {advance && <p>{'批准申请 ' + advance.code + ' · 本申请尚可关联 ' + advance.available + ' 元。员工发放单列借款应收科目，原款及付款对方须与申请员工对应。'}</p>}
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        <div className="business-form-grid">
          {text('查找原资金', 'source_query', 'search', { maxLength: '160' }, false)}
          <button type="button" onClick={findSource}>查询原资金</button>
          {select('已确认原资金', 'source_id', sources, { onChange: changeSource })}
          <button type="button" onClick={() => run(() => readSource(v.source_id), '原资金暂时无法读取，请稍后重试。')}>读取原资金</button>
        </div>
        <p id="cash-source-note">{notes.source}</p>
        <div className="business-form-grid">
          {text('办理日期', 'posting_date', 'date')}
          {select('银行科目', 'bank_account', accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })))}
          {select('退款对应原分类或关联', 'refund_of', parents.map((x) => ({ id: x.id, label: x.data.code + ' · ' + (kindLabels[x.kind.replace('erp_business_', '')] ?? '') + ' · ' + x.data.total + ' 元' })),
            { hidden: !refund, onChange: changeRefund })}
        </div>
        {journal ? (
          <>
            <div id="cash-classification-refs" className="business-form-grid" hidden={refund}>
              {REFS.map(([k, label]) => select(label, 'ref_' + k, (masters[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), { required: false }))}
            </div>
            <div id="cash-classification-lines">
              {lines.map((x, i) => (
                <fieldset key={x.id} data-cash-line={x.id} aria-label={'分类明细 ' + (i + 1)}>
                  <legend>分类明细</legend>
                  <div className="business-form-grid">
                    {refund ? (
                      <label>退款对应原分类<select name="parent_line_id" required value={x.parent_line_id} onChange={(e) => setLine(x.id, { parent_line_id: e.target.value })}>
                        <option value="">请选择</option>
                        {parentSlots.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                      </select></label>
                    ) : (
                      <label>分类科目<select name="account" required value={x.account} onChange={(e) => setLine(x.id, { account: e.target.value })}>
                        <option value="">请选择</option>
                        {lineAccounts.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                      </select></label>
                    )}
                    <label>本次金额（元）<input name="amount" type="number" required min="0.01" step="0.01" value={x.amount} onChange={(e) => setLine(x.id, { amount: e.target.value })} /></label>
                    <label>分类说明<input name="summary" type="text" required maxLength={200} value={x.summary} onChange={(e) => setLine(x.id, { summary: e.target.value })} /></label>
                  </div>
                  {!fixed && <button type="button" onClick={() => { setLines((all) => all.filter((y) => y.id !== x.id)); touched(); }}>移除此明细</button>}
                </fieldset>
              ))}
            </div>
            {!fixed && <button type="button" onClick={() => { setLines((all) => [...all, blankLine()]); touched(); }}>添加分类明细</button>}
          </>
        ) : (
          <>
            <div className="business-form-grid">
              {select('已有入账类型', 'target_kind', TARGET_KINDS, { onChange: changeTargetKind })}
              {text('查找原单编号', 'target_query', 'search', { maxLength: '160' }, false)}
              <button type="button" onClick={findTarget}>查询已有入账</button>
              {select('对应已入账原单', 'target_document_id', targets)}
              {select('原采购资金分配（如适用）', 'native_purchase_allocation_id', allocations, { required: false })}
            </div>
            <p id="cash-target-note">{notes.target}</p>
          </>
        )}
        <label>资金对方与业务对应依据<textarea name="party_relation" minLength={6} maxLength={1000} required value={v.party_relation} onChange={(e) => set('party_relation', e.target.value)} /></label>
        <label>本次办理原因<textarea name="reason" minLength={6} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <p>沿用原资金已确认原件；保存后可补充分类依据，再提交其他审批人核对。</p>
        <button type="submit" disabled={busy}>保存待审批草稿</button>
      </form>
    </>
  );
}
